#!/bin/sh
set -eu

echo "Waiting for database..."
python - <<'PY'
import os
import sys
import time

import dj_database_url
import psycopg

database_url = os.environ.get("DATABASE_URL", "").strip()
if not database_url:
    print("DATABASE_URL is not set; skipping DB wait (SQLite mode).")
    sys.exit(0)

cfg = dj_database_url.parse(database_url)
deadline = time.time() + 60
last_error = None
while time.time() < deadline:
    try:
        with psycopg.connect(
            host=cfg.get("HOST") or "localhost",
            port=cfg.get("PORT") or 5432,
            user=cfg.get("USER") or "",
            password=cfg.get("PASSWORD") or "",
            dbname=cfg.get("NAME") or "",
            connect_timeout=3,
        ) as conn:
            conn.execute("SELECT 1")
        print("Database is ready.")
        sys.exit(0)
    except Exception as exc:
        last_error = exc
        time.sleep(1)

print(f"Database not ready: {last_error}", file=sys.stderr)
sys.exit(1)
PY

if [ -n "${REDIS_URL:-}" ]; then
  echo "Waiting for Redis..."
  python - <<'PY'
import os
import sys
import time

import redis

url = os.environ["REDIS_URL"]
deadline = time.time() + 60
last_error = None
while time.time() < deadline:
    try:
        client = redis.from_url(url, socket_connect_timeout=2)
        client.ping()
        print("Redis is ready.")
        sys.exit(0)
    except Exception as exc:
        last_error = exc
        time.sleep(1)

print(f"Redis not ready: {last_error}", file=sys.stderr)
sys.exit(1)
PY
fi

echo "Running migrations..."
python manage.py migrate --noinput

echo "Collecting static files..."
python manage.py collectstatic --noinput

WORKERS="${GUNICORN_WORKERS:-3}"
TIMEOUT="${GUNICORN_TIMEOUT:-300}"
BIND="${GUNICORN_BIND:-0.0.0.0:8000}"

echo "Starting Gunicorn (workers=${WORKERS}, timeout=${TIMEOUT})..."
exec gunicorn core.wsgi:application \
  --bind "${BIND}" \
  --workers "${WORKERS}" \
  --timeout "${TIMEOUT}" \
  --access-logfile - \
  --error-logfile -
