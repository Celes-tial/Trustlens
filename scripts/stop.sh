#!/bin/bash
cd "$(dirname "$0")/.."
. scripts/lib.sh
for f in .run/api.pid .run/worker.pid .run/searxng.pid; do stop_ours "$f"; done
stop_ours .run/tunnel.pid cloudflared
echo "API, worker, web search and phone tunnel stopped. Postgres and Redis keep running (brew services stop postgresql@16 redis)."
