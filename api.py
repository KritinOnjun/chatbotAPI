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

Then open the widget (main.html). It calls this server.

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
import uuid

from fastapi import Cookie, Depends, FastAPI, File, HTTPException, Response, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from langchain_core.documents import Document
from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.output_parsers import StrOutputParser
from langchain_google_genai import ChatGoogleGenerativeAI, GoogleGenerativeAIEmbeddings
from langchain_chroma import Chroma

from create_db import rebuild_vector_db
from utils import create_prompt_template, format_context

# ---------------------------------------------------------------------------
# Config -- keep these in sync with chatbot.py
# ---------------------------------------------------------------------------
CHAT_MODEL = "gemini-flash-latest"
EMBED_MODEL = "models/gemini-embedding-001"
DB_PATH = "./data/chroma_db"
K = 5
# Chroma similarity distance (L2-squared; lower = more similar) above which a
# match is considered irrelevant noise rather than an actual product match.
# Calibrated empirically: on-topic queries scored ~0.46-0.60 (specific English
# queries like "dog towel" against a generically-worded "pet" product ran
# close to 0.60), off-topic/greeting messages scored ~0.72-0.79 -- 0.65 keeps
# a comfortable margin below that while not cutting off real matches.
RELEVANCE_DISTANCE_THRESHOLD = 0.65
MAX_HISTORY_MESSAGES = 10      # keep the last N messages (5 exchanges) per session

# Matches a price the customer names explicitly, e.g. "199 บาท" / "199 thb" / "฿199".
PRICE_MENTION_RE = re.compile(r"(?:฿\s*(\d+(?:\.\d+)?))|(\d+(?:\.\d+)?)\s*(?:บาท|thb)", re.IGNORECASE)

# Which website origins may call this API from the browser.
# For local testing "*" is fine. In production, lock it down, e.g.
# ALLOWED_ORIGINS = ["https://24care.shop", "https://www.24care.shop"]
ALLOWED_ORIGINS = ["*"]

# ---------------------------------------------------------------------------
# Admin panel -- single hardcoded admin, no user database. Credentials and the
# session-signing secret come from the environment (set them in .env.local),
# never commit real values.
# ---------------------------------------------------------------------------
ADMIN_USERNAME = os.environ.get("ADMIN_USERNAME", "")
ADMIN_PASSWORD = os.environ.get("ADMIN_PASSWORD", "")
ADMIN_SESSION_SECRET = os.environ.get("ADMIN_SESSION_SECRET", "")
ADMIN_COOKIE_SECURE = os.environ.get("ADMIN_COOKIE_SECURE", "false").lower() == "true"
ADMIN_SESSION_TTL_SECONDS = 12 * 3600  # 12 hours

if not (ADMIN_USERNAME and ADMIN_PASSWORD and ADMIN_SESSION_SECRET):
    print(
        "WARNING: ADMIN_USERNAME / ADMIN_PASSWORD / ADMIN_SESSION_SECRET not set "
        "-- the /admin panel is disabled until these are set in .env.local."
    )

CONFIG_PATH = "./data/config.json"
PRODUCTS_PATH = "./data/products.json"

# ---------------------------------------------------------------------------
# Admin image uploads -- icons and greeting-bubble pictures can be uploaded
# directly (png/jpg/gif/webp) instead of only pasted as an external URL.
# Saved under data/uploads and served back out at /uploads/<file>.
# ---------------------------------------------------------------------------
UPLOAD_DIR = "./data/uploads"
os.makedirs(UPLOAD_DIR, exist_ok=True)
MAX_UPLOAD_BYTES = 8 * 1024 * 1024  # 8 MB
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
    "fab_logo_url": "logo.png",
    "dot_logo_url": "logo.png",
}

# ---------------------------------------------------------------------------
# Load the heavy RAG components ONCE at import time (embeddings + LLM are slow
# to spin up, so we never want to do this per request).
# ---------------------------------------------------------------------------
print("Loading embeddings, vector DB and LLM ... (first start can take a while)")

llm = ChatGoogleGenerativeAI(model=CHAT_MODEL, temperature=0.3)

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


def load_widget_config() -> dict:
    if os.path.exists(CONFIG_PATH):
        with open(CONFIG_PATH, encoding="utf-8") as f:
            data = json.load(f)
        # Back-compat: topics used to be a plain list[str] with no canned answer.
        data["topics"] = [
            {"label": t, "answer": ""} if isinstance(t, str) else t
            for t in data.get("topics", [])
        ]
        return data
    return DEFAULT_WIDGET_CONFIG


def save_widget_config(data: dict) -> None:
    with open(CONFIG_PATH, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


def extract_upload_urls(cfg: dict) -> set[str]:
    """Every /uploads/... URL referenced by a widget config (icons + greeting
    bubble pictures), so we can tell which uploaded files are still in use."""
    urls = set()
    for key in ("fab_logo_url", "dot_logo_url"):
        value = cfg.get(key)
        if value:
            urls.add(value)
    for line in cfg.get("greeting_lines", []):
        if isinstance(line, dict) and line.get("type") == "image" and line.get("content"):
            urls.add(line["content"])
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
# FastAPI app
# ---------------------------------------------------------------------------
app = FastAPI(title="Q-VIRA / QARE Chatbot API")

app.add_middleware(
    CORSMiddleware,
    allow_origins=ALLOWED_ORIGINS,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.mount("/uploads", StaticFiles(directory=UPLOAD_DIR), name="uploads")


class ChatRequest(BaseModel):
    session_id: str
    message: str


class ResetRequest(BaseModel):
    session_id: str


class LoginRequest(BaseModel):
    username: str
    password: str


class GreetingLine(BaseModel):
    type: str   # "text" (HTML string) or "image" (URL)
    content: str


class TopicChip(BaseModel):
    label: str            # chip text, e.g. "📦 Track your order"
    answer: str = ""      # canned reply shown on click; empty = ask the LLM as before


class WidgetConfig(BaseModel):
    greeting_lines: list[GreetingLine]
    topics: list[TopicChip]
    fab_logo_url: str
    dot_logo_url: str


@app.get("/health")
def health():
    """The widget hits this to show 'Chatbot Connected'."""
    return {"status": "ok"}


@app.get("/config")
def get_config():
    """Public: the widget fetches greeting lines + quick-reply chips from here."""
    return load_widget_config()


@app.post("/admin/login")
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
        raise HTTPException(status_code=400, detail="File too large (max 8MB)")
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


@app.get("/admin", response_class=HTMLResponse)
def admin_page():
    with open("./admin.html", encoding="utf-8") as f:
        return f.read()


@app.post("/reset")
def reset(req: ResetRequest):
    """Called when the user ends the chat -- drops that session's history."""
    with get_lock(req.session_id):
        SESSIONS.pop(req.session_id, None)
    return {"status": "reset"}


@app.post("/chat")
def chat(req: ChatRequest):
    """
    One turn of conversation. Mirrors the body of the while-loop in chatbot.py:
    retrieve products -> build context -> invoke chain -> update history.
    """
    message = req.message.strip()
    if not message:
        return {"reply": "กรุณาพิมพ์คำถามของคุณได้เลยครับ 😊", "sources": []}

    # Serialize turns within a single session (across sessions they run in
    # parallel via FastAPI's threadpool, since these endpoints are sync `def`).
    with get_lock(req.session_id):
        history = SESSIONS.setdefault(req.session_id, [])

        # Retrieve products and drop anything too dissimilar to be a real
        # match (e.g. greetings/off-topic messages), so both the LLM's
        # context and the product cards only reflect genuine matches.
        docs_with_scores = db.similarity_search_with_score(message, k=K)
        semantic_docs = [d for d, score in docs_with_scores if score <= RELEVANCE_DISTANCE_THRESHOLD]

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
        reply = chain.invoke({
            "context": context,
            "chat_history": history,
            "input": [human],
        })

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
