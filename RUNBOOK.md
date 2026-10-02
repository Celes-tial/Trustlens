# TrustLens demo runbook

Ollama is a host program, not a container. Stance classification records a
failure code when it is not running. SearXNG is optional. PostgreSQL and Redis
are required for a real investigation.

## What was started on this machine

Docker is not installed here. PostgreSQL 18 and Redis 5 were started from
local binaries, and the API and worker were started with the 32-bit Python
3.14 interpreter using the pure-Python `pg8000` driver. The compose file
still targets PostgreSQL 16 and `psycopg` inside Linux containers.

```
# PostgreSQL data dir
%LOCALAPPDATA%\trustlens-local\pgdata
# Redis
%LOCALAPPDATA%\trustlens-local\redis-server.exe --bind 127.0.0.1 --port 6379 --protected-mode yes
```

From `backend/`, with the database URL pointing at the running server:

```
$env:DATABASE_URL = "postgresql+pg8000://trustlens:changeme@127.0.0.1:5432/trustlens"
$env:REDIS_URL = "redis://127.0.0.1:6379/0"
$env:CORS_ALLOWED_ORIGINS = "http://localhost:3000,http://127.0.0.1:3000"
py -3.14 -m alembic upgrade head
py -3.14 -m sourceroot.api.serve
py -3.14 -m sourceroot.worker
```

Health: `http://127.0.0.1:8000/api/health`

Frontend, from `frontend/`:

```
$env:NEXT_PUBLIC_TRUSTLENS_API_URL = "http://127.0.0.1:8000"
$env:NEXT_PUBLIC_USE_MOCKS = "false"
npm run dev
```

Open `http://localhost:3000`, paste a claim, and wait for the report.

## Docker path

When Docker is available, from the repository root:

```
docker compose up --build
```

The migrate service runs `alembic upgrade head` once before the API and worker
start. Postgres data is the named volume `trustlens-postgres`. Postgres and
Redis listen on `127.0.0.1` only.

Stop: `docker compose down`

Reset demo data: `docker compose down -v`

## Checks

```
py -3.14 -m pytest
py -3.14 -m pytest tests/live/test_live_postgres.py tests/live/test_live_redis.py -o addopts= -m "live_postgres or live_redis"
```

## Demo checklist

Verified on this machine against the host PostgreSQL and Redis processes, not against `docker compose`:

- [x] Postgres accepts connections
- [x] Redis accepts PING
- [x] GET /api/health returns ok
- [x] GET /api/ready returns ok
- [x] Worker is listening on the trustlens queue
- [x] Frontend loads
- [x] Submit returns queued
- [x] Progress events change stage
- [x] Report renders
- [x] Evidence text is the stored passage
- [x] Source trail uses stored relations
- [x] A down provider leaves a limitation instead of a crash
