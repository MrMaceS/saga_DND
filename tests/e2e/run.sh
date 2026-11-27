#!/usr/bin/env bash
# Поднимает сервер на временной БД и свободном порту и прогоняет сквозную проверку фронтенда.
# Нужны node 20+ и `npm install` в этой папке.
set -euo pipefail
cd "$(dirname "$0")/../.."
PORT=${PORT:-$(python3 -c "import socket; s=socket.socket(); s.bind(('127.0.0.1',0)); print(s.getsockname()[1])")}
DB=$(mktemp -d)/e2e.db
DATABASE_URL="sqlite+aiosqlite:///$DB" GEMINI_API_KEY="" GROQ_API_KEY="" DEV=1 \
  python3 -m uvicorn app.main:app --host 127.0.0.1 --port "$PORT" > /tmp/e2e-server-$PORT.log 2>&1 &
SERVER=$!
trap 'kill $SERVER 2>/dev/null || true; wait $SERVER 2>/dev/null || true' EXIT
for _ in $(seq 1 80); do
  curl -sf "http://127.0.0.1:$PORT/health" >/dev/null && break
  kill -0 $SERVER 2>/dev/null || { echo "Сервер не запустился:"; tail -20 /tmp/e2e-server-$PORT.log; exit 3; }
  sleep 0.25
done
BASE="http://127.0.0.1:$PORT" node tests/e2e/e2e.mjs
