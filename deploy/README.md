# Store Setup, RAG Ingestion & AWS Deployment Guide

## 1. Per-Store Configuration (`BOT_STORE_CONFIG_DIR`)

Each store enabled for the assistant has a JSON file `<store_uuid>.json` in [`stores/`](../stores), named by the store's
**Store-UUID** (never by its domain), for example
[`stores/56695974416925887669406417382718.json`](../stores/56695974416925887669406417382718.json) for South Jackson Furniture.

Format validated by `bot/store_config.py`:
```json
{
  "store_name": "South Jackson Furniture",
  "allowed_domains": ["southjacksonfurniture.com"],
  "vertical": "furniture",
  "enabled": true,
  "shipping_example": "We currently ship only within the USA",
  "scrub_terms": ["brooklyn", "jamaica"],
  "catalog_rules": []
}
```
Supported verticals: `general`, `furniture`, `electronics`, `veterinary`, `tires_wheels`.

---

## 2. RAG Database Schema & Per-Store Ingestion

1. **Apply the schema (one-time):**
   ```bash
   python rag/apply_schema.py            # works from any folder; reads RAG_DB_URL from .env or the environment
   # Or if migrating an existing single-store table:
   python rag/migrate_add_store_uuid.py 56695974416925887669406417382718
   ```

2. **Run the ingestion for one store or all enabled stores in `stores/`:**
   ```bash
   python rag/ingest_store.py 56695974416925887669406417382718          # FAQs, policy/guide pages and products
   python rag/ingest_store.py 56695974416925887669406417382718 --skip-products   # pages only (minutes, not hours)
   python rag/ingest_store.py --all --config-dir stores
   ```
   Scratch files are named per store (`chunks_<uuid>.jsonl`, `products_<uuid>.jsonl`, `products_scope_<uuid>.json`), so
   two stores can be ingested at the same time. A full product run makes one API call per product (hours for a large
   catalog) and keeps a CPU busy: run it at a quiet time, ideally not on the host that serves chat.

---

## 3. Deploying on AWS (1 Worker, Private Address Next to the API)

### 3.1 Install

```bash
# A dedicated service user (no login shell) that owns only what it must write
sudo useradd --system --home /opt/b3-bot --shell /usr/sbin/nologin b3bot

# Copy the code from a clean git checkout: NEVER rsync your working folder. It holds the dev .env, logs, events,
# eval runs and a client database dump (rag/*.sql), none of which belong on a server.
git clone <bot repo> /tmp/b3-bot && cd /tmp/b3-bot && git checkout <release tag or commit>
sudo mkdir -p /opt/b3-bot
sudo rsync -a --delete --exclude .git --exclude .env --exclude '*.sql' --exclude logs/ --exclude events/ \
     --exclude eval_runs/ --exclude '*.jsonl' --exclude .venv/ --exclude .cache/ ./ /opt/b3-bot/
sudo mkdir -p /opt/b3-bot/events /opt/b3-bot/logs /opt/b3-bot/.cache/huggingface
sudo chown -R b3bot:b3bot /opt/b3-bot/events /opt/b3-bot/logs /opt/b3-bot/.cache

# Virtualenv: CPU-only torch FIRST, otherwise pip pulls the CUDA build and several GB of nvidia packages
sudo python3 -m venv /opt/b3-bot/.venv
sudo /opt/b3-bot/.venv/bin/pip install "torch>=2.4,<3" --index-url https://download.pytorch.org/whl/cpu
sudo /opt/b3-bot/.venv/bin/pip install -r /opt/b3-bot/requirements.txt

# Download the embedding model once, as the service user, into the cache the service uses (needs huggingface.co)
sudo -u b3bot HF_HOME=/opt/b3-bot/.cache/huggingface /opt/b3-bot/.venv/bin/python -c \
     "import sys; sys.path.insert(0, '/opt/b3-bot'); from bot.embeddings import embed_query; print(len(embed_query('test')))"
```
The last command must print `768`.

### 3.2 Configure `/opt/b3-bot/.env`

```env
BOT_SERVICE_KEY=<shared-secret-or-per-store-json-map>
BOT_STORE_CONFIG_DIR=/opt/b3-bot/stores
BOT_EVENTS_DIR=/opt/b3-bot/events
# The store API (the "api" app), NOT mw. Locally that is port 8001, with no /api suffix.
BOT_API_BASE_URL=http://127.0.0.1:8001
RAG_DB_URL=postgresql://...

# Model: OpenAI (planned) ...
SJ_LLM_PROVIDER=openai
OPENAI_API_KEY=<key>
SJ_LLM_MODEL=<a current small OpenAI model>
# ... or Groq
# SJ_LLM_PROVIDER=groq
# GROQ_API_KEY=<key>
# SJ_LLM_MODEL=openai/gpt-oss-20b
# Backups, tried in order when the main provider is rate-limited (429) or down (5xx). Each needs its own key.
# provider or provider:model; SJ_LLM_MODEL does not apply to them. A 429'd provider is skipped for the cooldown.
# SJ_LLM_FALLBACK=gemini,groq:llama-3.3-70b-versatile
# GEMINI_API_KEY=<key>
# SJ_LLM_FALLBACK_COOLDOWN=60

# Time limits (defaults shown). mw gives up after 30 s, Ringg gives a tool 30 s.
# SJ_LLM_TIMEOUT=20          one model call
# SJ_LLM_MAX_RETRIES=1
# BOT_TURN_DEADLINE=25       a whole chat turn (0 = off, only for eval runs)
# BOT_API_TIMEOUT=10         one store API call (timeouts are not retried)

# Ringg
RINGG_WEBHOOK_SECRET=<secret>
RINGG_TOOLS_KEY=<secret or per-agent JSON map>
RINGG_AGENT_STORES={"<agent id>": "*"}
```
Permissions: `sudo chown root:b3bot /opt/b3-bot/.env && sudo chmod 640 /opt/b3-bot/.env`.

### 3.3 Start the service ([`deploy/bot.service`](bot.service))

```bash
sudo cp /opt/b3-bot/deploy/bot.service /etc/systemd/system/bot.service
sudo systemctl daemon-reload
sudo systemctl enable --now bot.service
curl -s http://127.0.0.1:8100/health      # {"ok": true}: the process answers
curl -s http://127.0.0.1:8100/ready       # {"ok": true, "policy_search": "ready", "model": "ready"}; 503 if not
journalctl -u bot -f                      # logs (time, level, logger, message; never customer text)
```
`policy_search` is `loading` for about 30 s after a start while the embedding model loads. Use `/ready`, not `/health`,
for monitoring and load-balancer checks.

### 3.4 Public route for Ringg ([`deploy/nginx-ringg.conf`](nginx-ringg.conf))

The bot listens on `127.0.0.1` only. Ringg's cloud reaches `/ringg/tools/*` and `/webhooks/ringg` through an HTTPS reverse
proxy that exposes those two paths and nothing else (`/chat` stays private to mw). Install the nginx file, get a
certificate, then point B3 DEV's ten tool URLs and its webhook at the new `https://` host instead of ngrok.

### 3.5 Point `mw` at the bot

```env
BOT_SERVICE_URL=http://127.0.0.1:8100
BOT_SERVICE_KEY=<same-secret>
BOT_SERVICE_TIMEOUT=30
BOT_CHAT_ENABLED=true
```

### 3.6 Updating

Same as 3.1 from a new checkout of the release (the rsync excludes keep `.env`, events, logs, the virtualenv and the
model cache), then
`sudo /opt/b3-bot/.venv/bin/pip install -r /opt/b3-bot/requirements.txt` and `sudo systemctl restart bot`, then check
`/ready`.
