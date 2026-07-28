# Ollama WebHub

Django chat application integrated with the [Ollama](https://ollama.com/) API and optionally with a TEOR persona dialogue service. Users can create chat threads, pick AI models, send text and images, use built-in tools, and manage chat history. When TEOR is enabled, the same UI switches into a persona-based dialogue mode with emotional state and relationship metrics.

## Features

### Authentication & access
- User login and logout
- Optional public registration (`REGISTRATION_ENABLED`)
- Per-user chat and persona isolation

### Chat management (Ollama mode)
- Create, edit, and delete chat threads
- System prompt, temperature, context window (`num_ctx`), and model selection per thread
- Request mode: multi-turn **Chat** or single **Response**
- Response delivery: **Stream** (token-by-token) or **One-time** (full reply)
- Clear all messages in a thread without deleting the thread itself

### Ollama integration
- Model list from the Ollama server (cached, embedding models excluded)
- Ollama connection status shown in the UI
- Automatic model capability detection (vision / multimodal, reasoning, tools)
- Chat and generate API modes
- Configurable context limit (`CHAT_MAX_CONTEXT_MESSAGES`)

### Tools (Ollama)
- Optional tool calling for models that advertise tool support
- Built-in tools: datetime, calculator, dice, UUID, hash, base64, units, text stats, JSON format
- Tool call / result turns streamed to the UI and stored in chat history

### Multimodal & reasoning
- Image uploads for vision-capable models (validated with Pillow, size-limited)
- Images stored on disk under `media/chat_images/` and sent to Ollama as base64
- Automatic cleanup of image files when messages or threads are deleted
- Optional thinking / reasoning for supported models
- Collapsible reasoning blocks in the chat UI

### TEOR mode (optional)
- UI switch between **Ollama** and **TEOR** when `TEOR_ENABLED=True`
- User TEOR profile (display name, age, gender, description) used as interlocutor
- Create, open, and delete TEOR personas (local avatar + remote persona id)
- Dialogue turns via the TEOR FastAPI service (`TEOR_API_URL`)
- Live debug panel: emotion, amygdala state, OCEAN traits, trust, affection, relationship summary
- Emotion labels on assistant messages
- Chat clear / persona delete synced with TEOR

### Chat UI
- Real-time SSE streaming of assistant responses
- Stop generation mid-stream
- Edit user messages with automatic regeneration
- Regenerate assistant or user messages
- Markdown rendering with sanitized HTML (nh3) and syntax highlighting (Pygments)
- Copy and download buttons for code blocks
- Expandable fullscreen chat layout
- Toast notifications

### Operations
- Prometheus metrics at `/metrics` (IP-restricted when `DEBUG=False`; prefer Apache `Require ip`)
- Health check at `/health/` (database + cache)
- Rate limiting on the stream endpoint (`CHAT_STREAM_RATE`; shared via Redis in production)
- Static files via WhiteNoise; media via Apache `Alias` in production
- Docker Compose: Gunicorn + Postgres + Redis
- Production security headers / HSTS when `DEBUG=False`

## Stack

| Component | Technology |
|-----------|------------|
| Backend | Django 5.2 + Gunicorn |
| Database | SQLite (dev) / Postgres 16 (prod) |
| Cache | LocMem (dev) / Redis (prod) |
| LLM API | Ollama REST API |
| Persona API | TEOR FastAPI (optional) |
| Images | Pillow |
| Markdown | Markdown + Pygments + nh3 |
| Static files | WhiteNoise |
| UI | Bootstrap 5, vanilla JavaScript |
| Metrics | django-prometheus |
| Rate limiting | django-ratelimit |
| Reverse proxy | Apache 2 (example vhost included) |

## Prerequisites

- Python 3.12+
- Ollama server running locally or on a remote host
- (Optional) TEOR API service when using TEOR mode
- For production: Docker, Docker Compose, Apache 2 with `ssl`, `proxy`, `proxy_http`, `headers`

## Installation (development)

```bash
git clone https://github.com/BTemplar/OllamaWebHub.git
cd OllamaWebHub

python -m venv .venv
.venv\Scripts\activate        # Windows
# source .venv/bin/activate   # Linux / macOS

pip install -r requirements.txt
copy .env.example .env        # Windows: copy | Linux/macOS: cp
# Edit .env with your values

python manage.py migrate
python manage.py createsuperuser
python manage.py runserver
```

Open http://localhost:8000

Without `DATABASE_URL` / `REDIS_URL`, the app uses SQLite and LocMem cache.

## Production (Docker + Apache2)

### 1. Configure environment

```bash
cp .env.example .env
# Set at least:
#   SECRET_KEY=<strong-random-value>
#   DEBUG=False
#   ALLOWED_HOSTS=gpt.example.com
#   CSRF_TRUSTED_ORIGINS=https://gpt.example.com
#   REGISTRATION_ENABLED=False
#   POSTGRES_PASSWORD=<strong-password>
#   OLLAMA_API_URL=http://host.docker.internal:11434/api
```

Compose injects `DATABASE_URL` and `REDIS_URL` for the `web` service. Keep `ALLOWED_HOSTS` and `CSRF_TRUSTED_ORIGINS` on the **same** hostname (include `https://` in CSRF origins).

### 2. Start the stack

```bash
docker compose up -d --build
docker compose exec web python manage.py createsuperuser
```

Gunicorn is published as `${WEB_PORT:-3000}:8000` (matches the sample Apache `ProxyPass`). Entrypoint runs migrations and `collectstatic`; **static is served by WhiteNoise** from the container — no Apache `/static/` Alias.

### 3. Apache reverse proxy

Use the sample vhost: [`deploy/apache-vhost.example.conf`](deploy/apache-vhost.example.conf).

Important points:

- Set `RequestHeader set X-Forwarded-Proto "https"` so Django cookies / HSTS work
- `ProxyTimeout 300` and `flushpackets=on` for SSE chat streaming
- Proxy `/` (including `/static/`) to Gunicorn; WhiteNoise handles static
- `Alias /media/` to the host bind mount (`/var/www/gpt/media` by default in compose); `ProxyPass /media/ !`
- Restrict `/metrics` with `Require ip` at Apache (and `AuthType None` if you use Basic Auth)

Create the media dir once on the app host:

```bash
sudo mkdir -p /var/www/gpt/media
sudo chown 1000:1000 /var/www/gpt/media   # or the container appuser UID
```

You can remove the old `/var/www/gpt/staticfiles` Alias from Apache — it is unused after the switch to Docker.

Reload Apache after enabling modules and the site.

### 4. Health check

```bash
curl -fsS https://gpt.example.com/health/
# {"status":"ok","database":"ok","cache":"ok"}
```

### Migrating from SQLite to Postgres

Recommended path on a quiet system:

```bash
# On the old instance
python manage.py dumpdata --natural-foreign --natural-primary \
  -e contenttypes -e auth.permission -e sessions -o backup.json

# Start compose (empty Postgres), then:
docker compose exec -T web python manage.py loaddata backup.json
```

Copy `media/` into the media volume. Alternatively use `pgloader` for a direct SQLite → Postgres transfer.

## Configuration

Copy `.env.example` to `.env` and adjust as needed:

| Variable | Description | Default |
|----------|-------------|---------|
| `SECRET_KEY` | Django secret key | dev placeholder |
| `DEBUG` | Debug mode | `True` |
| `ALLOWED_HOSTS` | Comma-separated hosts | `localhost,127.0.0.1` |
| `CSRF_TRUSTED_ORIGINS` | Comma-separated origins (scheme required) | `http://localhost,http://127.0.0.1` |
| `REGISTRATION_ENABLED` | Allow public user sign-up | `True` |
| `DATABASE_URL` | Postgres URL; omit for SQLite | _(empty → SQLite)_ |
| `REDIS_URL` | Redis URL; omit for LocMem | _(empty → LocMem)_ |
| `USE_X_FORWARDED_HOST` | Trust `X-Forwarded-Host` from Apache | `True` |
| `SECURE_SSL_REDIRECT` | Redirect HTTP→HTTPS when `DEBUG=False` (keep `False` behind Apache TLS) | `False` |
| `SECURE_HSTS_SECONDS` | HSTS max-age when `DEBUG=False` | `31536000` |
| `OLLAMA_API_URL` | Ollama API base URL | `http://localhost:11434/api` |
| `TEOR_ENABLED` | Enable TEOR UI mode and endpoints | `False` |
| `TEOR_API_URL` | TEOR FastAPI base URL | `http://localhost:8000` |
| `TEOR_REQUEST_TIMEOUT` | TEOR HTTP timeout in seconds | `300` |
| `CHAT_MAX_CONTEXT_MESSAGES` | Max messages sent to Ollama per request | `50` |
| `CHAT_MAX_IMAGE_SIZE_BYTES` | Max upload size for chat images | `10485760` (10 MB) |
| `CHAT_STREAM_RATE` | Rate limit for the stream endpoint (per user) | `30/m` |
| `OLLAMA_MODELS_CACHE_SECONDS` | TTL for cached model list and Ollama status | `60` |
| `METRICS_ALLOWED_IPS` | IPs allowed to scrape `/metrics` when `DEBUG=False` | `127.0.0.1` |
| `POSTGRES_PASSWORD` | Compose Postgres password | `change-me` |
| `GUNICORN_WORKERS` | Gunicorn worker count | `3` |
| `GUNICORN_TIMEOUT` | Gunicorn timeout (SSE / long TEOR calls) | `300` |

When `DEBUG=False`, set a strong `SECRET_KEY`, configure `ALLOWED_HOSTS` and `CSRF_TRUSTED_ORIGINS`, and restrict metrics at Apache. Prefer Apache `Require ip` for `/metrics` over relying only on Django `REMOTE_ADDR` (which is often `127.0.0.1` behind a proxy).

For TEOR mode, run the TEOR service separately, set `TEOR_ENABLED=True`, and point `TEOR_API_URL` at that service. Complete **My profile** in the UI before chatting with personas.

## Ollama setup

```bash
ollama pull llama3
ollama serve
```

For vision models, pull a multimodal model (for example `llava`) and enable **Multimodal** when creating or editing a chat. For reasoning models, enable **Reasoning enabled** and optionally **Show reasoning in UI**. For tool-capable models, enable **Tools enabled**.

## Running tests

```bash
python manage.py test ollama core
```

## Project structure

```
.
├── accounts/                 # Login, registration, auth context
├── core/                     # Django settings, URLs, health, metrics
├── ollama/                   # Chat app (Ollama + TEOR)
│   ├── image_processor.py    # Image validation, storage paths, cleanup
│   ├── ollama_api.py         # Ollama HTTP client
│   ├── teor_api.py           # TEOR HTTP client
│   ├── teor_services.py      # TEOR profiles, personas, dialogue helpers
│   ├── tools.py              # Built-in tool schemas and executors
│   ├── services.py           # Model cache, message building, streaming / tools
│   ├── sse.py                # Server-Sent Events helpers
│   ├── signals.py            # Image file cleanup on message delete
│   ├── views.py              # Chat UI, stream, TEOR endpoints
│   ├── models.py             # ChatBranch, ChatMessage, TEOR models
│   └── tests.py              # Unit / security tests
├── deploy/                   # entrypoint.sh, Apache vhost example
├── templates/                # HTML templates (chat, accounts)
├── static/                   # CSS and JavaScript (chat UI, modals, uploads)
├── media/                    # Uploaded images (created at runtime)
├── Dockerfile
├── docker-compose.yml
├── .env.example              # Environment template
└── manage.py
```

## License

MIT — see [LICENSE.txt](LICENSE.txt).

Author: Oleg Rud · GitHub: [@BTemplar](https://github.com/BTemplar)
