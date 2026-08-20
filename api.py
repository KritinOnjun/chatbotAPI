"""
HTTP API for the QARE / Q-VIRA RAG chatbot.

This wraps the SAME retrieval + chain setup you already have in chatbot.py and
exposes it over HTTP so the web chat widget can talk to it. Your other files
(utils.py, create_db.py, preprocess_data.py) are unchanged -- this only adds a
web layer on top.

Run it:
    pip install -r requirements.txt
    export GOOGLE_API_KEY=...          # https://aistudio.google.com/apikey
    uvicorn api:app --host 0.0.0.0 --port 8000

The widget itself lives in the WordPress plugin (wordpress-plugin/qvira-chat-widget/),
which calls this server. Manage its content at /admin.

Endpoints:
    GET  /health                        -> {"status": "ok"}
    POST /chat   {session_id, message}  -> {"reply": "...", "sources": [...]}
    POST /reset  {session_id}           -> {"status": "reset"}
    GET  /config                        -> {"greeting_lines": [...], "topics": [...]}
    POST /admin/login  {username, password} -> sets admin_session cookie
    POST /admin/logout                  -> clears admin_session cookie
    GET  /admin/config  (admin only)    -> current widget config
    POST /admin/config  (admin only)    -> save widget config
    GET  /admin/products  (admin only)  -> current product catalog
    POST /admin/products  (admin only)  -> save product catalog
    POST /admin/upload  (admin only)    -> upload an image/gif, returns {"url": "/uploads/..."}
    POST /admin/rebuild  (admin only)   -> re-embed products.json into Chroma
    GET  /admin                         -> admin HTML page (login + editor)
"""

import hashlib
import hmac
import json
import os
import re
import threading
import time
import traceback
import uuid
from collections import defaultdict, deque
from concurrent.futures import ThreadPoolExecutor

import anyio
import nh3
from fastapi import Cookie, Depends, FastAPI, File, Header, HTTPException, Request, Response, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from langchain_core.documents import Document
from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.output_parsers import StrOutputParser
from langchain_google_genai import ChatGoogleGenerativeAI, GoogleGenerativeAIEmbeddings
from langchain_chroma import Chroma

from create_db import rebuild_vector_db
from utils import create_prompt_template, format_context, process_image_bytes

# ---------------------------------------------------------------------------
# Config -- keep these in sync with chatbot.py
# ---------------------------------------------------------------------------
CHAT_MODEL = "gemini-2.5-flash"
EMBED_MODEL = "models/gemini-embedding-001"
DB_PATH = "./data/chroma_db"
K = 5
# Chroma similarity distance (L2-squared; lower = more similar) above which a
# match is considered irrelevant noise rather than an actual product match.
# Calibrated empirically: on-topic queries scored ~0.46-0.71 (real customer
# phrasing runs measurably higher than specific product names -- "I want
# something for my dog" scored 0.65-0.67, "I want a gift for my dog" scored
# ~0.708), off-topic/greeting messages scored as low as ~0.7255. 0.72 is
# about as high as this can go without starting to risk false-positive
# product cards on genuinely off-topic messages -- terser phrasings like a
# bare "gift for my dog" (~0.735) still fall outside this margin and won't
# surface products; fixing that needs richer product descriptions, not a
# higher threshold.
RELEVANCE_DISTANCE_THRESHOLD = 0.72
MAX_HISTORY_MESSAGES = 10      # keep the last N messages (5 exchanges) per session

# Matches a price the customer names explicitly, e.g. "199 บาท" / "199 thb" / "฿199".
PRICE_MENTION_RE = re.compile(r"(?:฿\s*(\d+(?:\.\d+)?))|(\d+(?:\.\d+)?)\s*(?:บาท|thb)", re.IGNORECASE)

# Query keywords that signal which brand's products should be ranked first.
# QARE is the daily-use default (no boost needed); FLIKX (sport/gym/training)
# and QARE PETS (pet products) share enough wording with QARE's own
# descriptions (e.g. QARE mentions "athletes who sweat easily") that vector
# similarity alone sometimes ranks QARE ahead of the brand that should
# actually win for these queries. This nudges the right brand back to the front.
BRAND_INTENT_KEYWORDS: dict[str, list[str]] = {
    "FLIKX": [
        "sport", "sports", "gym", "workout", "work out", "training", "train",
        "exercise", "fitness", "run", "running", "jog", "sweat",
        "กีฬา", "ฟิตเนส", "ออกกำลังกาย", "เข้ายิม", "ยิม", "วิ่ง", "เทรนนิ่ง", "ซับเหงื่อ",
    ],
    "QARE PETS": [
        "pet", "pets", "dog", "dogs", "cat", "cats", "puppy", "kitten",
        "สัตว์เลี้ยง", "หมา", "สุนัข", "แมว", "ลูกหมา", "ลูกแมว",
    ],
}


def detect_brand_intent(message: str) -> str | None:
    """If the message names a sport/gym or pet context, return the brand that
    should be prioritized (FLIKX or QARE PETS). None if there's no such signal,
    leaving QARE's default daily-use ranking untouched."""
    lowered = message.lower()
    for brand, keywords in BRAND_INTENT_KEYWORDS.items():
        if any(kw in lowered for kw in keywords):
            return brand
    return None

# Which website origins may call this API from the browser.
#ALLOWED_ORIGINS = ["https://24care.shop", "https://www.24care.shop"]
ALLOWED_ORIGINS = ["*"]
# Shared secret the widget must send as an "X-API-Key" header on /chat,
# /reset, /config. Set in .env.local and put the same value in the WordPress
# plugin's "API key" settings field. Left unset, these endpoints stay open
# (matches the previous behavior) -- but anyone can then script requests
# straight at your Gemini-backed /chat and run up your API bill, so set this
# before going live on a public server.
WIDGET_API_KEY = os.environ.get("WIDGET_API_KEY", "")
MAX_MESSAGE_LENGTH = 2000

if not WIDGET_API_KEY:
    print(
        "WARNING: WIDGET_API_KEY not set -- /chat, /reset, and /config accept "
        "requests from anyone. Set WIDGET_API_KEY in .env.local and put the "
        "same value in the WordPress plugin's 'API key' field to lock these down."
    )

# ---------------------------------------------------------------------------
# Admin panel -- single hardcoded admin, no user database. Credentials and the
# session-signing secret come from the environment (set them in .env.local),
# never commit real values.
# ---------------------------------------------------------------------------
ADMIN_USERNAME = os.environ.get("ADMIN_USERNAME", "")
ADMIN_PASSWORD = os.environ.get("ADMIN_PASSWORD", "")
ADMIN_SESSION_SECRET = os.environ.get("ADMIN_SESSION_SECRET", "")
# Defaults to secure (cookie only sent over HTTPS) since this runs on a real
# server in production. Set ADMIN_COOKIE_SECURE=false in .env.local only for
# local dev over plain http (e.g. via run_dev.sh).
ADMIN_COOKIE_SECURE = os.environ.get("ADMIN_COOKIE_SECURE", "true").lower() == "true"
ADMIN_SESSION_TTL_SECONDS = 12 * 3600  # 12 hours

if not (ADMIN_USERNAME and ADMIN_PASSWORD and ADMIN_SESSION_SECRET):
    print(
        "WARNING: ADMIN_USERNAME / ADMIN_PASSWORD / ADMIN_SESSION_SECRET not set "
        "-- the /admin panel is disabled until these are set in .env.local."
    )

CONFIG_PATH = "./data/config.json"
PRODUCTS_PATH = "./data/products.json"
FEEDBACK_PATH = "./data/feedback.json"

# ---------------------------------------------------------------------------
# Admin image uploads -- icons and greeting-bubble pictures can be uploaded
# directly (png/jpg/gif/webp) instead of only pasted as an external URL.
# Saved under data/uploads and served back out at /uploads/<file>.
# ---------------------------------------------------------------------------
UPLOAD_DIR = "./data/uploads"
os.makedirs(UPLOAD_DIR, exist_ok=True)
MAX_UPLOAD_BYTES = 11 * 1024 * 1024  # 11 MB -- sanity/DoS limit on the ORIGINAL upload, not the processed output
UPLOAD_CONTENT_TYPES = {
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/gif": ".gif",
    "image/webp": ".webp",
}
DEFAULT_WIDGET_CONFIG = {
    "greeting_lines": [
        {
            "type": "text",
            "content": (
                '<span class="lead">สวัสดีครับ ผมชื่อ Mr.Q 🙋</span> ผู้ช่วยจาก Q-VIRA '
                "พิมพ์คำถามหรือสิ่งที่คุณกำลังมองหาเข้ามาได้เลยครับ"
            ),
        },
    ],
    "topics": [],
    "fab_logo_url": "logo.gif",
    "dot_logo_url": "logo.gif",
    "chip_color": "#EAF7F0",
    "chip_text_color": "#1F7A54",
    "quick_shortcuts": [
        {"label": "review", "brands": []},
        {"label": "products", "brands": []},
    ],
    "membership_cards": [],
}

# ---------------------------------------------------------------------------
# Load the heavy RAG components ONCE at import time (embeddings + LLM are slow
# to spin up, so we never want to do this per request).
# ---------------------------------------------------------------------------
print("Loading embeddings, vector DB and LLM ... (first start can take a while)")

# timeout/max_retries bound how long a single Gemini HTTP attempt can take --
# but google-genai has its OWN internal retry loop underneath langchain's, so
# these alone don't cap the total worst case. CHAT_INVOKE_TIMEOUT_SECONDS
# (used in the /chat handler below) is the hard outer bound regardless of
# how many attempts happen inside there.
llm = ChatGoogleGenerativeAI(model=CHAT_MODEL, temperature=0.3, timeout=30, max_retries=3)
CHAT_INVOKE_TIMEOUT_SECONDS = 55
# Sized for ~50+ concurrent devices with headroom -- see the anyio limiter
# bump on the FastAPI app below, which is the OTHER, easy-to-miss cap on
# concurrent /chat requests (every sync `def` endpoint, not just this pool,
# shares that one).
CHAT_CONCURRENCY = 80
chat_executor = ThreadPoolExecutor(max_workers=CHAT_CONCURRENCY, thread_name_prefix="chat-invoke")

embeddings = GoogleGenerativeAIEmbeddings(model=EMBED_MODEL, task_type="retrieval_query")

db = Chroma(
    persist_directory=DB_PATH,
    collection_name="products",
    embedding_function=embeddings,
)

# Same chain as chatbot.py: prompt template piped into the Gemini LLM.
chain = create_prompt_template() | llm | StrOutputParser()

print("Ready. Chatbot API is up.")

# ---------------------------------------------------------------------------
# Per-session chat history, kept in memory. Each browser chat sends a
# session_id; we keep that conversation's messages so the bot has context.
# For one small shop on a single worker this is enough. If you later run
# multiple workers, move this into a shared store (e.g. Redis).
# ---------------------------------------------------------------------------
SESSIONS: dict[str, list] = {}
LOCKS: dict[str, threading.Lock] = {}
_locks_guard = threading.Lock()


def get_lock(session_id: str) -> threading.Lock:
    """One lock per session so a user's turns are processed in order."""
    with _locks_guard:
        lock = LOCKS.get(session_id)
        if lock is None:
            lock = threading.Lock()
            LOCKS[session_id] = lock
        return lock


def find_exact_price_matches(message: str) -> list[Document]:
    """
    If the customer names a specific price (e.g. "199 บาท"), look products up
    directly by that exact price in metadata. Vector similarity alone can't
    reliably match an exact number -- it found the wrong product for "the
    towel that's 199 THB" because none of the semantically-closest products
    actually cost 199, and the model guessed instead of admitting that.
    """
    match = PRICE_MENTION_RE.search(message)
    if not match:
        return []
    price = float(match.group(1) or match.group(2))
    result = db.get(where={"$or": [{"price": {"$eq": price}}, {"price_promo": {"$eq": price}}]})
    return [
        Document(page_content=text, metadata=metadata)
        for text, metadata in zip(result.get("documents", []), result.get("metadatas", []))
    ]


# ---------------------------------------------------------------------------
# Admin session tokens -- a signed "expiry.signature" string, no server-side
# session store needed. Verified with HMAC so it can't be forged without
# ADMIN_SESSION_SECRET.
# ---------------------------------------------------------------------------
def make_session_token() -> str:
    expiry = str(int(time.time()) + ADMIN_SESSION_TTL_SECONDS)
    sig = hmac.new(ADMIN_SESSION_SECRET.encode(), expiry.encode(), hashlib.sha256).hexdigest()
    return f"{expiry}.{sig}"


def verify_session_token(token: str) -> bool:
    try:
        expiry_str, sig = token.split(".", 1)
    except ValueError:
        return False
    expected_sig = hmac.new(ADMIN_SESSION_SECRET.encode(), expiry_str.encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(sig, expected_sig):
        return False
    return int(expiry_str) > time.time()


def require_admin(admin_session: str | None = Cookie(default=None)) -> None:
    if not admin_session or not verify_session_token(admin_session):
        raise HTTPException(status_code=401, detail="Not authenticated")


def require_api_key(x_api_key: str | None = Header(default=None)) -> None:
    """Guards /chat, /reset, /config. No-op if WIDGET_API_KEY isn't configured,
    so the endpoints stay open until an operator opts in."""
    if not WIDGET_API_KEY:
        return
    if not x_api_key or not hmac.compare_digest(x_api_key, WIDGET_API_KEY):
        raise HTTPException(status_code=401, detail="Invalid or missing API key")


# ---------------------------------------------------------------------------
# Rate limiting -- in-memory per-IP sliding window. Same single-worker
# assumption as SESSIONS/LOCKS above (fine for "one small shop on one
# uvicorn worker"); move to Redis if this ever runs with multiple workers.
# ---------------------------------------------------------------------------
RATE_LIMIT_WINDOWS: dict[str, deque] = defaultdict(deque)
_rate_limit_guard = threading.Lock()


def _rate_limited(key: str, max_requests: int, window_seconds: int) -> bool:
    now = time.time()
    with _rate_limit_guard:
        window = RATE_LIMIT_WINDOWS[key]
        while window and window[0] <= now - window_seconds:
            window.popleft()
        if len(window) >= max_requests:
            return True
        window.append(now)
        return False


def client_ip(request: Request) -> str:
    """Real client IP behind a reverse proxy (nginx, etc.) comes in via
    X-Forwarded-For; fall back to the direct connection for local dev."""
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.client.host if request.client else "unknown"


def require_chat_rate_limit(request: Request) -> None:
    if _rate_limited(f"chat:{client_ip(request)}", max_requests=20, window_seconds=60):
        raise HTTPException(status_code=429, detail="Too many messages -- please slow down.")


def require_login_rate_limit(request: Request) -> None:
    if _rate_limited(f"login:{client_ip(request)}", max_requests=5, window_seconds=900):
        raise HTTPException(status_code=429, detail="Too many login attempts -- try again later.")


def require_feedback_rate_limit(request: Request) -> None:
    if _rate_limited(f"feedback:{client_ip(request)}", max_requests=10, window_seconds=600):
        raise HTTPException(status_code=429, detail="Too many feedback submissions -- try again later.")


# ---------------------------------------------------------------------------
# Greeting-line HTML sanitization -- the admin panel lets greeting bubbles use
# a bit of HTML (e.g. <span class="lead">), but that HTML is rendered as raw
# innerHTML on every page of the site via the WordPress plugin. Stripping it
# down to a safe formatting subset means a compromised/phished admin session
# can't be used to plant a site-wide <script> payload.
# ---------------------------------------------------------------------------
ALLOWED_GREETING_TAGS = {"span", "strong", "b", "i", "em", "br", "a"}
# "rel" is deliberately not allowed here -- link_rel below forces
# rel="noopener noreferrer" on every link instead of trusting admin input.
ALLOWED_GREETING_ATTRS = {"span": {"class"}, "a": {"href", "target"}}


def sanitize_greeting_html(html: str) -> str:
    return nh3.clean(
        html,
        tags=ALLOWED_GREETING_TAGS,
        attributes=ALLOWED_GREETING_ATTRS,
        link_rel="noopener noreferrer",
    )


def load_widget_config() -> dict:
    if os.path.exists(CONFIG_PATH):
        with open(CONFIG_PATH, encoding="utf-8") as f:
            data = json.load(f)
        # Back-compat: topics used to be a plain list[str] with no canned answer,
        # and later had a single "image" string instead of an "images" list.
        topics = []
        for t in data.get("topics", []):
            if isinstance(t, str):
                t = {"label": t, "answer": ""}
            if "images" not in t:
                old_image = t.pop("image", "")
                t["images"] = [old_image] if old_image else []
            topics.append(t)
        data["topics"] = topics
        return data
    return DEFAULT_WIDGET_CONFIG


def save_widget_config(data: dict) -> None:
    with open(CONFIG_PATH, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


def extract_upload_urls(cfg: dict) -> set[str]:
    """Every /uploads/... URL referenced by a widget config (icons, greeting
    bubble pictures, topic chip pictures), so we can tell which uploaded
    files are still in use."""
    urls = set()
    for key in ("fab_logo_url", "dot_logo_url"):
        value = cfg.get(key)
        if value:
            urls.add(value)
    for line in cfg.get("greeting_lines", []):
        if isinstance(line, dict) and line.get("type") == "image" and line.get("content"):
            urls.add(line["content"])
    for topic in cfg.get("topics", []):
        if isinstance(topic, dict):
            for url in topic.get("images", []):
                if url:
                    urls.add(url)
            for child in topic.get("children", []):
                if isinstance(child, dict):
                    for url in child.get("images", []):
                        if url:
                            urls.add(url)
    for card in cfg.get("membership_cards", []):
        if isinstance(card, dict) and card.get("image"):
            urls.add(card["image"])
    return {u for u in urls if u.startswith("/uploads/")}


def delete_upload(url: str) -> None:
    """Remove an uploaded file given its /uploads/<filename> URL. Rejects
    anything that isn't a bare filename so this can't be used to delete
    outside UPLOAD_DIR."""
    filename = url[len("/uploads/"):]
    if not filename or "/" in filename or "\\" in filename:
        return
    path = os.path.join(UPLOAD_DIR, filename)
    if os.path.isfile(path):
        try:
            os.remove(path)
        except OSError:
            pass


def load_products() -> list:
    with open(PRODUCTS_PATH, encoding="utf-8") as f:
        return json.load(f)


def save_products(products: list) -> None:
    with open(PRODUCTS_PATH, "w", encoding="utf-8") as f:
        json.dump(products, f, ensure_ascii=False, indent=4)


# ---------------------------------------------------------------------------
# Feedback -- the star rating + optional comment shown at the end of a chat.
# Appended to a flat JSON list; small volume expected, so no DB needed.
# ---------------------------------------------------------------------------
_feedback_guard = threading.Lock()


def load_feedback() -> list:
    if not os.path.exists(FEEDBACK_PATH):
        return []
    with open(FEEDBACK_PATH, encoding="utf-8") as f:
        return json.load(f)


def append_feedback(entry: dict) -> None:
    with _feedback_guard:
        items = load_feedback()
        items.append(entry)
        with open(FEEDBACK_PATH, "w", encoding="utf-8") as f:
            json.dump(items, f, ensure_ascii=False, indent=2)


# ---------------------------------------------------------------------------
# FastAPI app
# ---------------------------------------------------------------------------
app = FastAPI(title="Q-VIRA / QARE Chatbot API")


@app.on_event("startup")
async def _raise_thread_limiter() -> None:
    """Every sync `def` endpoint (chat, config, admin/*, ...) runs through
    Starlette's shared thread pool, which anyio caps at 40 by default -- and
    /chat occupies one of those threads for its whole Gemini call (up to
    CHAT_INVOKE_TIMEOUT_SECONDS), not just briefly. Left at the default, that
    40-thread ceiling -- not chat_executor's own worker count -- is what
    actually limits how many concurrent /chat requests get processed at all.
    """
    anyio.to_thread.current_default_thread_limiter().total_tokens = CHAT_CONCURRENCY


app.add_middleware(
    CORSMiddleware,
    allow_origins=ALLOWED_ORIGINS,
    allow_methods=["*"],
    allow_headers=["*"],
)

class CachedStaticFiles(StaticFiles):
    """Adds long-lived, immutable caching to /uploads. Safe because a new
    upload always gets a fresh UUID filename (see admin_upload) -- a given
    URL's bytes never change, except for a one-off migration script that
    resizes already-uploaded files in place (run before this ships, so no
    client ever caches a stale giant version under the immutable header)."""
    def file_response(self, *args, **kwargs):
        response = super().file_response(*args, **kwargs)
        response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
        return response


app.mount("/uploads", CachedStaticFiles(directory=UPLOAD_DIR), name="uploads")


class ChatRequest(BaseModel):
    session_id: str
    message: str


class ResetRequest(BaseModel):
    session_id: str


class FeedbackRequest(BaseModel):
    session_id: str = ""
    rating: int = Field(ge=1, le=5)
    comment: str = ""


class LoginRequest(BaseModel):
    username: str
    password: str


class GreetingLine(BaseModel):
    type: str   # "text" (HTML string) or "image" (URL)
    content: str


class ChildTopicChip(BaseModel):
    """A sub-chip revealed when its parent TopicChip is tapped. Same shape as
    TopicChip minus `children` -- nesting is capped at one level on purpose."""
    label: str
    answer: str = ""
    images: list[str] = []
    color: str = ""
    text_color: str = ""


class TopicChip(BaseModel):
    label: str                          # chip text, e.g. "📦 Track your order"
    answer: str = ""                    # canned reply shown on click; empty = ask the LLM as before
    images: list[str] = []              # pictures shown alongside the answer, in order; empty = text only
    color: str = ""                      # this chip's background color; empty = use chip_color
    text_color: str = ""                 # this chip's text color; empty = use chip_text_color
    children: list[ChildTopicChip] = []  # sub-chips revealed on tap, shown alongside answer/images if both are set


class ReviewBrand(BaseModel):
    """One brand chip shown after tapping a quick-shortcut button (e.g.
    "review"/"products") -- tapping it plays its videos, Facebook-embed style."""
    label: str
    color: str = ""
    text_color: str = ""
    videos: list[str] = []  # plain Facebook video/reel URLs, e.g. https://www.facebook.com/reel/<id>
                             # -- turned into the facebook.com/plugins/video.php embed at render time.


class QuickShortcut(BaseModel):
    """A persistent button shown above the composer (e.g. "review"/
    "products") -- separate from TopicChip/`topics` above. Each shortcut owns
    its own brand list, so "review" and "products" can show different videos
    for the same brand instead of sharing one pool."""
    label: str
    brands: list[ReviewBrand] = []


def _default_quick_shortcuts() -> list["QuickShortcut"]:
    return [QuickShortcut(label="review"), QuickShortcut(label="products")]


class MembershipCard(BaseModel):
    """A full-page lightbox shown when a chat image matching `image` is
    tapped (e.g. one of the "Q-VIRA Family" tier-card pictures) -- covers the
    whole page, not just the widget panel, with this card's own details and
    a signup CTA. Matched purely by image URL, so it isn't tied to any one
    topic -- any chip image whose URL matches `image` becomes clickable."""
    image: str                    # must match one of a topic's `images` URLs to become clickable
    heading: str = ""             # title/intro block, shown above the benefits list
    benefits: list[str] = []      # bullet list, e.g. "Welcome 50 Point"
    note: str = ""                 # secondary block below the benefits, e.g. tier-maintenance conditions
    cta_label: str = "สมัครเลย"
    cta_url: str = ""


class WidgetConfig(BaseModel):
    greeting_lines: list[GreetingLine]
    topics: list[TopicChip]
    fab_logo_url: str
    dot_logo_url: str
    chip_color: str = "#EAF7F0"        # default/fallback background color for chips without their own
    chip_text_color: str = "#1F7A54"   # default/fallback text color for chips without their own
    quick_shortcuts: list[QuickShortcut] = Field(default_factory=_default_quick_shortcuts)
    membership_cards: list[MembershipCard] = []


@app.get("/health")
def health():
    """The widget hits this to show 'Chatbot Connected'."""
    return {"status": "ok"}


@app.get("/config", dependencies=[Depends(require_api_key)])
def get_config():
    """Public: the widget fetches greeting lines + quick-reply chips from here."""
    return load_widget_config()


@app.post("/admin/login", dependencies=[Depends(require_login_rate_limit)])
def admin_login(req: LoginRequest, response: Response):
    valid = bool(ADMIN_USERNAME and ADMIN_PASSWORD) and hmac.compare_digest(
        req.username, ADMIN_USERNAME
    ) and hmac.compare_digest(req.password, ADMIN_PASSWORD)
    if not valid:
        raise HTTPException(status_code=401, detail="Invalid username or password")
    response.set_cookie(
        key="admin_session",
        value=make_session_token(),
        httponly=True,
        samesite="lax",
        secure=ADMIN_COOKIE_SECURE,
        max_age=ADMIN_SESSION_TTL_SECONDS,
    )
    return {"status": "ok"}


@app.post("/admin/logout")
def admin_logout(response: Response):
    response.delete_cookie("admin_session")
    return {"status": "ok"}


@app.get("/admin/config", dependencies=[Depends(require_admin)])
def get_admin_config():
    return load_widget_config()


@app.post("/admin/config", dependencies=[Depends(require_admin)])
def update_admin_config(cfg: WidgetConfig):
    new_data = cfg.model_dump()
    for line in new_data.get("greeting_lines", []):
        if line.get("type") == "text":
            line["content"] = sanitize_greeting_html(line["content"])
    # Clean up uploaded files that this save just stopped referencing (e.g. an
    # icon or greeting picture that got replaced), but keep any still in use
    # elsewhere in the config (the same upload can be reused in two fields).
    old_urls = extract_upload_urls(load_widget_config())
    new_urls = extract_upload_urls(new_data)
    for stale_url in old_urls - new_urls:
        delete_upload(stale_url)
    save_widget_config(new_data)
    return {"status": "saved"}


@app.post("/admin/upload", dependencies=[Depends(require_admin)])
async def admin_upload(file: UploadFile = File(...)):
    """Accepts a PNG/JPEG/GIF/WEBP image and returns a URL under /uploads/
    that can be dropped straight into fab_logo_url, dot_logo_url, or a
    greeting-bubble image field."""
    ext = UPLOAD_CONTENT_TYPES.get(file.content_type)
    if not ext:
        raise HTTPException(status_code=400, detail="Only PNG, JPEG, GIF, or WEBP images are allowed")
    contents = await file.read()
    if len(contents) > MAX_UPLOAD_BYTES:
        raise HTTPException(
            status_code=400,
            detail=f"File too large (max {MAX_UPLOAD_BYTES // (1024 * 1024)}MB)",
        )
    if ext != ".gif":  # GIFs: left completely untouched, see process_image_bytes
        try:
            contents = process_image_bytes(contents, ext)
        except Exception:
            raise HTTPException(status_code=400, detail="Could not process image -- file may be corrupt")
    filename = f"{uuid.uuid4().hex}{ext}"
    with open(os.path.join(UPLOAD_DIR, filename), "wb") as f:
        f.write(contents)
    return {"url": f"/uploads/{filename}"}


@app.get("/admin/products", dependencies=[Depends(require_admin)])
def get_admin_products():
    return load_products()


@app.post("/admin/products", dependencies=[Depends(require_admin)])
def update_admin_products(products: list[dict]):
    seen_ids = set()
    for p in products:
        product_id = str(p.get("product_id", "")).strip()
        if not product_id:
            raise HTTPException(status_code=400, detail="Every product needs a product_id")
        if product_id in seen_ids:
            raise HTTPException(status_code=400, detail=f"Duplicate product_id: {product_id}")
        seen_ids.add(product_id)
        if not str(p.get("description", "")).strip():
            raise HTTPException(status_code=400, detail=f"Product {product_id} needs a description")
    save_products(products)
    return {"status": "saved", "count": len(products)}


@app.post("/admin/rebuild", dependencies=[Depends(require_admin)])
def rebuild_products():
    return rebuild_vector_db()


@app.get("/admin/feedback", dependencies=[Depends(require_admin)])
def get_admin_feedback():
    """Newest first, so the admin panel doesn't need to sort client-side."""
    return list(reversed(load_feedback()))


@app.get("/admin", response_class=HTMLResponse)
def admin_page():
    with open("./admin.html", encoding="utf-8") as f:
        return f.read()


@app.post("/reset", dependencies=[Depends(require_api_key)])
def reset(req: ResetRequest):
    """Called when the user ends the chat -- drops that session's history."""
    with get_lock(req.session_id):
        SESSIONS.pop(req.session_id, None)
    return {"status": "reset"}


@app.post("/feedback", dependencies=[Depends(require_api_key), Depends(require_feedback_rate_limit)])
def feedback(req: FeedbackRequest):
    """Called from the end-of-chat star rating + comment survey."""
    comment = req.comment.strip()[:1000]
    append_feedback({
        "session_id": req.session_id,
        "rating": req.rating,
        "comment": comment,
        "created_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
    })
    return {"status": "saved"}


@app.post("/chat", dependencies=[Depends(require_api_key), Depends(require_chat_rate_limit)])
def chat(req: ChatRequest):
    """
    One turn of conversation. Mirrors the body of the while-loop in chatbot.py:
    retrieve products -> build context -> invoke chain -> update history.
    """
    message = req.message.strip()
    if not message:
        return {"reply": "กรุณาพิมพ์คำถามของคุณได้เลยครับ 😊", "sources": []}
    if len(message) > MAX_MESSAGE_LENGTH:
        raise HTTPException(
            status_code=400, detail=f"Message is too long (max {MAX_MESSAGE_LENGTH} characters)."
        )

    # Serialize turns within a single session (across sessions they run in
    # parallel via FastAPI's threadpool, since these endpoints are sync `def`).
    with get_lock(req.session_id):
        history = SESSIONS.setdefault(req.session_id, [])

        # Retrieve products and drop anything too dissimilar to be a real
        # match (e.g. greetings/off-topic messages), so both the LLM's
        # context and the product cards only reflect genuine matches.
        docs_with_scores = db.similarity_search_with_score(message, k=K)
        semantic_docs = [d for d, score in docs_with_scores if score <= RELEVANCE_DISTANCE_THRESHOLD]

        # If the message signals a sport/gym or pet context, put that brand's
        # matches first -- vector similarity alone sometimes ranks QARE's
        # daily-use products ahead of FLIKX/QARE PETS for these queries (see
        # detect_brand_intent). Stable sort: only reorders what's already
        # here, doesn't add or drop anything.
        intent_brand = detect_brand_intent(message)
        if intent_brand:
            semantic_docs.sort(key=lambda d: d.metadata.get("brand") != intent_brand)

        # If the customer named an exact price, put the real product(s) at
        # that price first -- semantic search alone can miss them entirely.
        exact_price_docs = find_exact_price_matches(message)
        seen_ids = set()
        docs = []
        for d in exact_price_docs + semantic_docs:
            product_id = d.metadata.get("product_id")
            if product_id in seen_ids:
                continue
            seen_ids.add(product_id)
            docs.append(d)
        docs = docs[:K]

        context = format_context(docs)

        human = HumanMessage(content=message)
        try:
            future = chat_executor.submit(chain.invoke, {
                "context": context,
                "chat_history": history,
                "input": [human],
            })
            reply = future.result(timeout=CHAT_INVOKE_TIMEOUT_SECONDS)
        except Exception:
            # Gemini occasionally returns transient 503s/504s ("high demand"),
            # and has its own internal retry loop underneath langchain's --
            # the future.result() timeout above is the hard outer bound
            # regardless of how many attempts happen inside there, so this
            # always responds quickly instead of leaving the widget hanging.
            # (The orphaned Gemini call, if still running, finishes in the
            # background and its result is simply discarded.)
            traceback.print_exc()
            return {
                "reply": "ขออภัยครับ ระบบ AI กำลังมีผู้ใช้งานหนาแน่น กรุณาลองใหม่อีกครั้งครับ 🙏",
                "sources": [],
            }

        # Persist this exchange, then trim so we stay inside the context window.
        history.append(human)
        history.append(AIMessage(content=reply))
        if len(history) > MAX_HISTORY_MESSAGES:
            del history[:-MAX_HISTORY_MESSAGES]

        # Structured product cards for the widget to render (image + link),
        # separate from the LLM's text reply. Only products with an image
        # are worth showing as a card.
        sources = [
            {
                "product_name": d.metadata.get("product_name"),
                "price": d.metadata.get("price_promo") or d.metadata.get("price"),
                "image_url": d.metadata.get("image_url"),
                "product_url": d.metadata.get("product_url"),
            }
            for d in docs
            if d.metadata.get("image_url")
        ]

    return {"reply": reply, "sources": sources}
