#!/usr/bin/env bash
# Run the scheduling agent in the terminal. Sets everything up the first time.
#   ./run.sh                    chat in a demo world (simulated calendars)
#   ./run.sh --random-case      run a random test case, show its grade, keep chatting
#   ./run.sh doctor             check your setup
#   ./run.sh --help             all options
set -euo pipefail
root="$(cd "$(dirname "$0")" && pwd)"
exe="$root/.venv/bin/scheduling-agent"
[ -x "$exe" ] || exe="$root/.venv/Scripts/scheduling-agent.exe"   # Git Bash on Windows
if [ ! -x "$exe" ]; then
  bash "$root/scripts/setup.sh"
  exe="$root/.venv/bin/scheduling-agent"; [ -x "$exe" ] || exe="$root/.venv/Scripts/scheduling-agent.exe"
fi
cd "$root"
exec "$exe" "$@"
