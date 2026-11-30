#!/usr/bin/env bash
# One-time local setup: virtual environment, agent + harness dependencies, .env, and a setup check.
#   ./scripts/setup.sh            (run.sh calls this automatically the first time)
# Re-run any time; it is safe to repeat.
set -euo pipefail
root="$(cd "$(dirname "$0")/.." && pwd)"
venv="$root/.venv"
if [ -x "$venv/bin/python" ]; then vpy="$venv/bin/python"; bindir="$venv/bin"
else vpy="$venv/Scripts/python.exe"; bindir="$venv/Scripts"; fi   # Git Bash on Windows

if [ ! -x "$vpy" ]; then
  py=""
  # The default model provider (GitHub Copilot) needs Python 3.11+.
  for c in python3.13 python3.12 python3.11 python3 python; do
    if command -v "$c" >/dev/null 2>&1 &&
       "$c" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)' 2>/dev/null; then
      py="$c"; break
    fi
  done
  [ -n "$py" ] || { echo "Python 3.11 or later is required. Install it and re-run." >&2; exit 1; }
  echo "Creating virtual environment in .venv ..."
  "$py" -m venv "$venv"
  if [ -x "$venv/bin/python" ]; then vpy="$venv/bin/python"; bindir="$venv/bin"
  else vpy="$venv/Scripts/python.exe"; bindir="$venv/Scripts"; fi
fi

echo "Installing the agent and harness dependencies ..."
"$vpy" -m pip install --quiet --upgrade pip
# Relative paths: Git Bash on Windows would hand a Windows Python an unusable /c/... path.
(cd "$root" && "$vpy" -m pip install --quiet -e "./agent[copilot,dev]" -r requirements.txt)

if [ ! -f "$root/.env" ]; then
  cp "$root/.env.example" "$root/.env"
  echo "Created .env from .env.example (model provider: GitHub Copilot). Edit it to use another provider."
fi

echo
(cd "$root" && "$bindir/scheduling-agent" doctor) || true
echo
echo "Next:  ./run.sh                 chat with the agent in a demo world"
echo "       ./run.sh --random-case   watch it handle a random test case"
