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

Then open the widget (ikea-chatbot-demo.html). It calls this server.

Endpoints:
    GET  /health                        -> {"status": "ok"}
    POST /chat   {session_id, message}  -> {"reply": "...", "sources": [...]}
    POST /reset  {session_id}           -> {"status": "reset"}
    GET  /config                        -> {"greeting_lines": [...], "topics": [...]}
    POST /admin/login  {username, password} -> sets admin_session cookie
    POST /admin/logout                  -> clears admin_session cookie
    GET  /admin/config  (admin only)    -> current widget config
    POST /admin/config  (admin only)    -> save widget config
    GET  /admin                         -> admin HTML page (login + editor)
"""

import hashlib
import hmac
import json
import os
import threading
import time

from fastapi import Cookie, Depends, FastAPI, HTTPException, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse
from pydantic import BaseModel

from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.output_parsers import StrOutputParser
from langchain_google_genai import ChatGoogleGenerativeAI, GoogleGenerativeAIEmbeddings
from langchain_chroma import Chroma

from utils import create_prompt_template, format_context

# ---------------------------------------------------------------------------
# Config -- keep these in sync with chatbot.py
# ---------------------------------------------------------------------------
CHAT_MODEL = "gemini-2.5-flash"
EMBED_MODEL = "models/gemini-embedding-001"
DB_PATH = "./data/chroma_db"
K = 5
MAX_HISTORY_MESSAGES = 10      # keep the last N messages (5 exchanges) per session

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
retriever = db.as_retriever(search_kwargs={"k": K})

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
            return json.load(f)
    return DEFAULT_WIDGET_CONFIG


def save_widget_config(data: dict) -> None:
    with open(CONFIG_PATH, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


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


class WidgetConfig(BaseModel):
    greeting_lines: list[GreetingLine]
    topics: list[str]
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
    save_widget_config(cfg.model_dump())
    return {"status": "saved"}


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
        return {"reply": "กรุณาพิมพ์คำถามของคุณได้เลยค่ะ 😊", "sources": []}

    # Serialize turns within a single session (across sessions they run in
    # parallel via FastAPI's threadpool, since these endpoints are sync `def`).
    with get_lock(req.session_id):
        history = SESSIONS.setdefault(req.session_id, [])

        # Retrieve relevant products and format them as context.
        docs = retriever.invoke(message)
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

        sources = [d.metadata.get("product_name") for d in docs]

    return {"reply": reply, "sources": sources}
