#!/bin/sh
# Install what is missing inside this folder, then start. Usage: ./start.sh [--demo]
set -eu
cd "$(dirname "$0")"

need() {
  echo "Missing: $1. Install it first: $2" >&2
  exit 1
}
command -v uv >/dev/null 2>&1 || need uv "https://docs.astral.sh/uv/getting-started/installation/"
command -v node >/dev/null 2>&1 || need "Node.js 24 or newer" "https://nodejs.org/"
[ "$(node -p 'process.versions.node.split(".")[0]')" -ge 24 ] ||
  need "Node.js 24 or newer (found $(node -v))" "https://nodejs.org/"

if [ ! -f .env ]; then
  (umask 077 && cp .env.example .env)
  echo "Created .env. Add your keys there, then start again to use them."
fi

# uv also downloads Python 3.13 when it is not installed.
uv sync -q --locked --no-dev --project backend

built=frontend/dist-entertainment/version.json
if [ ! -f "$built" ] || [ -n "$(find frontend/src frontend/public frontend/entertainment.html \
  frontend/package-lock.json frontend/vite.entertainment.config.ts -newer "$built" | head -1)" ]; then
  echo "Building the pages (first start, or after an update)..."
  (cd frontend && npm ci --silent && npm run build >/dev/null)
fi

exec backend/.venv/bin/python scripts/run.py "$@"
