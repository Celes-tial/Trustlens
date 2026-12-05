#!/bin/bash
# Opens TrustLens on a phone over HTTPS (phone browsers only allow the camera on HTTPS pages).
# A Cloudflare quick tunnel: no account, a new https://....trycloudflare.com address every run.
# The server stays bound to 127.0.0.1; only the tunnel, started from this Mac, reaches it.
#   scripts/tunnel.sh        start (run scripts/start.sh first)
#   scripts/tunnel.sh stop   stop the tunnel only (scripts/stop.sh also stops it)
cd "$(dirname "$0")/.."
. scripts/lib.sh
mkdir -p .run
stop_ours .run/tunnel.pid cloudflared
[ "$1" = "stop" ] && { echo "Phone tunnel stopped."; exit 0; }

command -v cloudflared >/dev/null || { echo "cloudflared is not installed. Install it with:  brew install cloudflared"; exit 1; }
LOCAL="http://127.0.0.1:${API_PORT:-8000}"
curl -s -o /dev/null --max-time 3 "$LOCAL/api/ready" || { echo "TrustLens is not running at $LOCAL. Run scripts/start.sh first."; exit 1; }

nohup cloudflared tunnel --no-autoupdate --url "$LOCAL" > .run/tunnel.log 2>&1 &
echo $! > .run/tunnel.pid
for _ in $(seq 1 30); do
  URL="$(grep -oE 'https://[a-z0-9-]+\.trycloudflare\.com' .run/tunnel.log | head -1)"
  [ -n "$URL" ] && break
  sleep 1
done
if [ -z "$URL" ]; then
  echo "The tunnel did not give an address within 30 s. See .run/tunnel.log."
  stop_ours .run/tunnel.pid cloudflared
  exit 1
fi
echo
echo "  Open on your phone:  $URL/"
echo
echo "  WARNING: TrustLens is now on the public internet. Anyone with this address can reach the login page"
echo "  (everything else needs a signed-in account). Stop it when you are done:  scripts/tunnel.sh stop"
# The learning loop keeps the raw text of failed investigations; with a public address that can be a stranger's text.
if grep -qiE '^LEARN_FROM_FAILURES=("|'"'"')?(true|1|yes)' backend/.env 2>/dev/null; then
  echo
  echo "  WARNING: LEARN_FROM_FAILURES is on, so text from anyone who uses this address may be saved on this Mac."
  echo "  For testing with other people, set LEARN_FROM_FAILURES=false in backend/.env and restart (scripts/start.sh)."
fi
