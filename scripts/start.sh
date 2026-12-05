#!/bin/bash
# Starts everything TrustLens needs and opens the app: Postgres, Redis, Ollama, the worker and the API.
cd "$(dirname "$0")/.."
ROOT="$PWD"
. scripts/lib.sh
scripts/check-js.sh || echo "WARNING: the frontend has a syntax error (above). The page will not work until it is fixed."
mkdir -p .run

command -v brew >/dev/null && {
  brew services start postgresql@16 >/dev/null 2>&1
  brew services start redis >/dev/null 2>&1
  export PATH="$(brew --prefix postgresql@16)/bin:$PATH"
}
pgrep -x ollama >/dev/null || pgrep -f "ollama serve" >/dev/null || { (open -a Ollama 2>/dev/null || nohup ollama serve >/dev/null 2>&1 &); sleep 3; }

# Web search (SearXNG), local only. Installed by scripts/setup.sh.
if [ -x searxng/venv/bin/python ] && ! curl -s -o /dev/null --max-time 2 http://127.0.0.1:8080/healthz; then
  SEARXNG_SETTINGS_PATH="$ROOT/searxng/settings.yml" nohup searxng/venv/bin/python searxng/src/searx/webapp.py > .run/searxng.log 2>&1 &
  echo $! > .run/searxng.pid
  sleep 6
fi

[ -f backend/.env ] || cp backend/.env.example backend/.env
load_env backend/.env
cd backend
# python.org Python has no CA certificates of its own; Supabase key download needs them.
# macOS aborts a forked worker child that touches system libraries (signal 6) unless this is set.
export OBJC_DISABLE_INITIALIZE_FORK_SAFETY=YES
export SSL_CERT_FILE="$(.venv/bin/python -c 'import certifi;print(certifi.where())')"
for _ in $(seq 1 15); do pg_isready -q 2>/dev/null && break; sleep 1; done
.venv/bin/python -m alembic upgrade head || { echo "Database is not ready. Run scripts/setup.sh once."; exit 1; }

stop_ours ../.run/worker.pid
stop_ours ../.run/api.pid
sleep 1
PYTHONDONTWRITEBYTECODE=1 nohup .venv/bin/python -m sourceroot.worker > ../.run/worker.log 2>&1 &
echo $! > ../.run/worker.pid
PYTHONDONTWRITEBYTECODE=1 nohup .venv/bin/python -m sourceroot.api.serve > ../.run/api.log 2>&1 &
echo $! > ../.run/api.pid
sleep 3
curl -s "http://${API_HOST:-127.0.0.1}:${API_PORT:-8000}/api/ready" && echo
echo "TrustLens: http://${API_HOST:-127.0.0.1}:${API_PORT:-8000}/   (logs in .run/)"
open "http://${API_HOST:-127.0.0.1}:${API_PORT:-8000}/" 2>/dev/null
