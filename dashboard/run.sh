#!/usr/bin/env bash
# Start the tradingview-mcp web dashboard on http://127.0.0.1:8420
# PROXY_ENABLED=false bypasses the optional Webshare proxy (see .env).
set -euo pipefail
cd "$(dirname "$0")/.."
export PROXY_ENABLED="${PROXY_ENABLED:-false}"
exec uv run --with fastapi --with "uvicorn[standard]" python dashboard/server.py
