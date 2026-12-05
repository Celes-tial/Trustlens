#!/bin/bash
# One-time setup for TrustLens on a Mac. Safe to run again.
# Installs PostgreSQL and Redis with Homebrew, creates the database, installs Python packages,
# and downloads the language model. Nothing here touches your Supabase project.
set -e
cd "$(dirname "$0")/.."
ROOT="$PWD"

command -v brew >/dev/null || { echo "Homebrew is needed first: https://brew.sh"; exit 1; }
command -v ollama >/dev/null || { echo "Install Ollama first: https://ollama.com/download"; exit 1; }

echo "1/5  PostgreSQL and Redis"
brew list postgresql@16 >/dev/null 2>&1 || brew install postgresql@16
brew list redis >/dev/null 2>&1 || brew install redis
brew services start postgresql@16 >/dev/null
brew services start redis >/dev/null
export PATH="$(brew --prefix postgresql@16)/bin:$PATH"
for _ in $(seq 1 20); do pg_isready -q && break; sleep 1; done

echo "2/5  Database 'trustlens' (development password from backend/.env.example)"
psql -d postgres -tc "SELECT 1 FROM pg_roles WHERE rolname='trustlens'" | grep -q 1 \
  || psql -d postgres -c "CREATE ROLE trustlens LOGIN PASSWORD 'changeme'"
psql -d postgres -tc "SELECT 1 FROM pg_database WHERE datname='trustlens'" | grep -q 1 \
  || createdb -O trustlens trustlens

echo "3/5  Python 3.14 environment"
PY=/Library/Frameworks/Python.framework/Versions/3.14/bin/python3.14
[ -x "$PY" ] || PY="$(command -v python3.14)" || { echo "Python 3.14 is required (python.org)."; exit 1; }
[ -d backend/.venv ] || "$PY" -m venv backend/.venv
backend/.venv/bin/python -m pip install -q --upgrade pip
backend/.venv/bin/python - <<'PYEOF' > /tmp/trustlens_requirements.txt
import tomllib
d = tomllib.load(open("backend/pyproject.toml", "rb"))
print("\n".join(d["project"]["dependencies"] + d["dependency-groups"]["dev"]))
PYEOF
backend/.venv/bin/python -m pip install -q -r /tmp/trustlens_requirements.txt
# RapidOCR, the second reader that checks the vision model on photos. Own venv: it runs as a child process.
[ -x backend/.ocr-venv/bin/python ] || "$PY" -m venv backend/.ocr-venv
backend/.ocr-venv/bin/python -m pip install -q rapidocr onnxruntime

echo "4/5  Database tables"
[ -f backend/.env ] || cp backend/.env.example backend/.env
set -a; . backend/.env; set +a
(cd backend && .venv/bin/python -m alembic upgrade head)

echo "4b   Web search (SearXNG, runs only on this computer)"
if [ ! -x searxng/venv/bin/python ]; then
  mkdir -p searxng
  [ -d searxng/src ] || git clone --depth 1 https://github.com/searxng/searxng.git searxng/src
  "$PY" -m venv searxng/venv
  searxng/venv/bin/python -m pip install -q --upgrade pip setuptools wheel
  searxng/venv/bin/python -m pip install -q -r searxng/src/requirements.txt
  (cd searxng/src && ../venv/bin/python -m pip install -q --use-pep517 --no-build-isolation -e .)
fi
if [ ! -f searxng/settings.yml ]; then
  cat > searxng/settings.yml <<YAML
use_default_settings: true
server:
  bind_address: "127.0.0.1"
  port: 8080
  secret_key: "$(python3 -c 'import secrets;print(secrets.token_hex(32))')"
  limiter: false
search:
  formats: [html, json]
YAML
fi

echo "5/5  Language model"
ollama list | grep -q "qwen3.5:9b" || ollama pull qwen3.5:9b

echo "Done. Start TrustLens with: scripts/start.sh"
