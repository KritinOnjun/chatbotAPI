# Q-VIRA Chat (Mr.Q)

A RAG shopping-assistant chatbot for the QARE / Q-VIRA product catalog. It has three parts:

- **API server** ([api.py](api.py)): FastAPI + LangChain + Chroma + Google Gemini. It answers chat messages using the product catalog and returns product cards.
- **Admin panel** ([admin.html](admin.html), served at `/admin`): edits the widget's greeting, topic chips, quick shortcuts, membership cards and the product catalog. It also handles image uploads, re-embedding the catalog and reading customer feedback.
- **WordPress plugin** ([wordpress-plugin/qvira-chat-widget/](wordpress-plugin/qvira-chat-widget/)): loads the chat widget on the shop site and points it at the API server.

```
WordPress site ──(widget.js, X-API-Key)──▶ FastAPI (api.py) ──▶ Chroma (data/chroma_db)
                                              │                 └─ Gemini embeddings
                                              └──▶ Gemini chat model
```

## Project layout

| Path | Purpose |
| --- | --- |
| [api.py](api.py) | HTTP API: chat, widget config, feedback, admin routes, `/uploads` static files |
| [utils.py](utils.py) | System prompt, context formatting, JSON export, image resize/compress |
| [preprocess_data.py](preprocess_data.py) | Loads the product source (CSV / Excel / SQL) and writes `data/products.json` |
| [create_db.py](create_db.py) | Embeds `data/products.json` into Chroma (add, update and remove by `product_id`) |
| [chatbot.py](chatbot.py) | Terminal chat client for testing retrieval and the prompt without the API |
| [migrate_uploads.py](migrate_uploads.py) | One-off: shrinks images uploaded before upload processing was added |
| [run_dev.sh](run_dev.sh) | Starts the API locally in the background |
| [docker/](docker/) | Dockerfile and docker-compose for deployment |
| `data/qvira_products.csv` | Source product catalog (default input to `preprocess_data.py`) |
| `data/products.json` | Generated catalog that gets embedded and edited from the admin panel |
| `data/config.json` | Widget content (greeting, chips, shortcuts, membership cards) |
| `data/chroma_db/`, `data/uploads/`, `data/feedback.json` | Runtime data (git-ignored) |

## Requirements

- Python 3.12 (the Docker image uses `python:3.12-slim`)
- A Google Gemini API key: https://aistudio.google.com/apikey
- WordPress 5.8+ and PHP 7.4+ for the plugin

## Setup

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

Create `.env.local` in the repo root. It is git-ignored, so never commit real values.

```bash
GOOGLE_API_KEY=...            # Gemini, used for chat and embeddings

# Admin panel. /admin stays disabled until all three are set.
ADMIN_USERNAME=...
ADMIN_PASSWORD=...
ADMIN_SESSION_SECRET=...      # long random string used to sign the session cookie
ADMIN_COOKIE_SECURE=false     # set false only for local http; leave unset (true) in production

# Shared secret the widget sends as the X-API-Key header.
# If unset, /chat, /reset, /config and /feedback are open to anyone.
WIDGET_API_KEY=...
```

## Build the product database

```bash
python preprocess_data.py   # source file -> data/products.json
python create_db.py         # data/products.json -> data/chroma_db
```

To change the data source, edit the block at the top of [preprocess_data.py](preprocess_data.py) (`DATA_SOURCE_TYPE` can be `csv`, `excel` or `sql`). Every row needs a unique `product_id`, which is used as the vector-store ID so re-runs update products instead of duplicating them.

Products edited in the admin panel are saved to `data/products.json`. Press **Rebuild** in the admin panel (`POST /admin/rebuild`) to re-embed them without restarting the server.

## Run

Local development:

```bash
./run_dev.sh
# API:    http://localhost:8000
# Admin:  http://localhost:8000/admin
# Logs:   /tmp/qvira_uvicorn.log
```

Or run it in the foreground:

```bash
set -a; source .env.local; set +a
uvicorn api:app --host 0.0.0.0 --port 8000
```

Test the bot in a terminal without the API:

```bash
python chatbot.py   # type "exit" to quit
```

Docker:

```bash
docker compose -f docker/docker-compose.yml up -d --build
```

The compose file reads `.env.local` and mounts `./data`, so the vector DB, uploads and config persist across rebuilds. Build the Chroma DB before starting the container, or run `create_db.py` inside it.

Run a **single uvicorn worker**. Chat sessions, per-session locks and rate limits are kept in memory. Running several workers would need a shared store such as Redis.

## API

| Method | Path | Auth | Description |
| --- | --- | --- | --- |
| GET | `/health` | none | `{"status": "ok"}` |
| POST | `/chat` | API key | `{session_id, message}` → `{reply, sources, error}` |
| POST | `/reset` | API key | `{session_id}`: clears that session's history |
| GET | `/config` | API key | Widget content from `data/config.json` |
| POST | `/feedback` | API key | `{session_id, rating 1–5, comment}` |
| GET | `/admin` | none | Admin panel page (login form) |
| POST | `/admin/login`, `/admin/logout` | none | Sets or clears the `admin_session` cookie |
| GET/POST | `/admin/config` | admin | Read or save widget config (greeting HTML is sanitized) |
| GET/POST | `/admin/products` | admin | Read or save `data/products.json` |
| POST | `/admin/upload` | admin | Upload png/jpg/webp/gif (max 11 MB), returns `{url: "/uploads/..."}` |
| POST | `/admin/rebuild` | admin | Re-embed the catalog into Chroma |
| GET | `/admin/feedback` | admin | Collected feedback |

"API key" means the `X-API-Key` header must match `WIDGET_API_KEY`, if that variable is set.

How `/chat` answers a message:

1. It retrieves the top 5 products from Chroma and drops weak matches (distance above `0.72`).
2. It moves FLIKX products first when the message mentions sport or gym, and QARE PETS products first when it mentions pets.
3. When the message names a price (such as `฿199` or `199 บาท`), products at exactly that price go first.
4. It calls Gemini with the system prompt from [utils.py](utils.py) and the last 10 messages of the session.
5. It returns the reply plus product cards. `error: true` means the model couldn't help (it emitted the `[[NO_ANSWER]]` marker) or Gemini failed or timed out after 55 s. The widget counts these toward its "contact admin" prompt.

Rate limits per IP: chat 20 per minute, login 5 per 15 minutes, feedback 10 per 10 minutes.

Model settings (`CHAT_MODEL`, `EMBED_MODEL`, `K`) are at the top of [api.py](api.py). Keep them in sync with [chatbot.py](chatbot.py) and [create_db.py](create_db.py).

## WordPress plugin

1. Zip the folder and upload it under **Plugins → Add New → Upload**:
   ```bash
   cd wordpress-plugin && zip -r qvira-chat-widget.zip qvira-chat-widget
   ```
2. Activate it, then open **Settings → Q-VIRA Chat** and set:
   - **Backend API URL**: where `api.py` is served, for example `https://chat.example.com`
   - **API key**: the same value as `WIDGET_API_KEY`
   - **Placement**: `footer` adds the widget to every page; `shortcode` shows it only where `[qvira_chat]` is placed
   - **Distance from bottom edge**: raise this if another floating button sits in the same corner

Before going live, restrict `ALLOWED_ORIGINS` in [api.py](api.py) to the shop's domains (it is currently `["*"]`) and serve the API over HTTPS so the secure admin cookie works.

## Maintenance

```bash
python migrate_uploads.py --dry-run   # preview
python migrate_uploads.py             # shrink oversized images in data/uploads in place
```

New uploads are resized automatically (long edge capped at 1200 px). GIFs are never modified.
