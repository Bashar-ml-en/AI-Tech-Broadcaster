#!/usr/bin/env bash
# Push the current code to the Reach server, install deps, run the tests there, restart the engine.
# Usage:  scripts/deploy_server.sh <server-ip> [--no-restart]
# Never copies secrets (config/.env) or live state (storage/*.db, state JSON): those move once, at
# cutover, by hand. The service is only (re)started if the tests pass on the server.
set -euo pipefail
HOST="${1:?usage: scripts/deploy_server.sh <server-ip> [--no-restart]}"
RESTART="${2:-}"
KEY="${REACH_SSH_KEY:-$HOME/.ssh/reach_oracle}"
SSH="ssh -i $KEY -o StrictHostKeyChecking=accept-new reach@$HOST"
cd "$(dirname "$0")/.."

rsync -az --delete -e "ssh -i $KEY" \
  --exclude '.git/' --exclude '.venv/' --exclude '__pycache__/' --exclude '.pytest_cache/' \
  --exclude 'video/remotion/node_modules/' --exclude 'config/.env*' --exclude 'storage/' \
  --exclude 'research_notes/' --exclude 'reports/' --exclude 'notebooks/' \
  ./ "reach@$HOST:/home/reach/reach/"
# Static assets the renderer needs (logos, music, wallpapers), never the live DBs or state.
rsync -az -e "ssh -i $KEY" storage/assets storage/brand_kit storage/logos storage/era_of_ai_logo.jpg \
  "reach@$HOST:/home/reach/reach/storage/"

$SSH 'cd ~/reach && ( [ -d .venv ] || ~/.local/bin/uv venv --python 3.11 .venv ) \
  && ~/.local/bin/uv pip install -q --python .venv/bin/python -r requirements.txt pytest \
  && PYTHONPATH=. .venv/bin/python -m pytest -q -x 2>&1 | tail -3'

if [ "$RESTART" != "--no-restart" ]; then
  $SSH 'sudo systemctl restart reach && sleep 5 && systemctl is-active reach'
fi
