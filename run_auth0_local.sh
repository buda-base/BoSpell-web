#!/usr/bin/env bash
# Local Auth0 smoke-test launcher. Reads per-machine config from a local,
# untracked `.env` (copy .env.example to .env and fill it in), prompts for the
# Client Secret privately (never echoed, never written to disk), and starts the
# backend with Auth0 switched on.
set -euo pipefail
cd "$(dirname "$0")"

# Load local, untracked config. `.env` is gitignored — put your Auth0 tenant
# values and local model paths there. See .env.example.
if [[ -f .env ]]; then
  set -a
  # shellcheck disable=SC1091
  source .env
  set +a
fi

: "${AUTH0_DOMAIN:?set AUTH0_DOMAIN in .env (see .env.example)}"
: "${AUTH0_CLIENT_ID:?set AUTH0_CLIENT_ID in .env (see .env.example)}"

export AUTH0_CALLBACK_URL="${AUTH0_CALLBACK_URL:-http://localhost:5174/callback}"
export AUTH0_LOGOUT_RETURN_URL="${AUTH0_LOGOUT_RETURN_URL:-http://localhost:5174/}"
export SESSION_SECRET="${SESSION_SECRET:-$(python3 -c 'import secrets;print(secrets.token_urlsafe(32))')}"
export DATABASE_URL="${DATABASE_URL:-sqlite+pysqlite:///$PWD/tispell_auth.db}"

# Run the real model on this machine (byT5 -> Hunspell -> particle fixer) when
# TISPELL_LIBRARY points at a checkout of the engine. Leave TISPELL_LIBRARY
# unset to use the Modal URL or the fake corrector instead.
export TISPELL_LOCAL="${TISPELL_LOCAL:-1}"
if [[ -n "${TISPELL_LIBRARY:-}" ]]; then
  export HF_HUB_OFFLINE="${HF_HUB_OFFLINE:-1}"
  export PYTHONPATH="${TISPELL_LIBRARY}${PYTHONPATH:+:$PYTHONPATH}"
fi

read -r -p "Your Auth0 login email (for admin role): " TISPELL_ADMIN_EMAILS
export TISPELL_ADMIN_EMAILS
read -r -s -p "Paste your Auth0 Client Secret (hidden): " AUTH0_CLIENT_SECRET
export AUTH0_CLIENT_SECRET
echo

# Prefer the /tmp model venv, but ONLY if it still works: /tmp gets swept by
# macOS, which can leave the venv's python present yet its packages gone. If it
# can't import uvicorn, fall back to the system python3.
PY="${TISPELL_PYTHON:-python3}"   # set TISPELL_PYTHON in .env to a venv with transformers>=5
if [[ -z "${TISPELL_PYTHON:-}" && -x /tmp/tispell-tf5/bin/python ]] && /tmp/tispell-tf5/bin/python -c "import uvicorn" 2>/dev/null; then
  PY="/tmp/tispell-tf5/bin/python"
fi
# Create any missing tables/columns first (the app itself does not; Render's start
# command does the same). Safe to re-run.
"$PY" -c "from tispell.db.engine import create_all; create_all()"
echo "Starting backend on http://127.0.0.1:8008 with Auth0 and the local TiSpell model..."
echo "(auto-reload is on: edits under tispell/ restart the server automatically)"
exec "$PY" -m uvicorn tispell.app:app --port 8008 --host 127.0.0.1 \
  --reload --reload-dir tispell
