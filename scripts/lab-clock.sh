#!/usr/bin/env bash
# lab-clock.sh — the one lab clock's entry point (docs/design/lab-clock.md).
#
# windowsill-clock.timer (03/09/15/21:00 local) -> windowsill-clock.service (oneshot)
# -> this script -> `python -m lab.clock tick`. Everything else — gates, the GPU
# lease, the CPU budget, the one commit, the ledger — lives in src/lab/clock.py.
#
#   scripts/lab-clock.sh              one tick
#   scripts/lab-clock.sh tick --plan  shadow mode: every decision, nothing run or written
#
# The repo is this script's parent directory (never a hardcoded home path), and the
# code that runs is this clone's own src/ (PYTHONPATH), not whatever tree the venv's
# editable install happens to point at.
set -u
REPO="${LAB_CLOCK_REPO:-$(CDPATH= cd -- "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)}"
export LAB_CLOCK_REPO="$REPO"
PY="${LAB_CLOCK_PY:-$REPO/.venv/bin/python3}"
export LAB_CLOCK_PY="$PY"
export TMPDIR="${TMPDIR:-$HOME/.cache/wtmp}"; mkdir -p "$TMPDIR"
cd "$REPO" || exit 1
[ "$#" -eq 0 ] && set -- tick
if [ ! -x "$PY" ]; then
  # No interpreter, no clock: say so plainly rather than die as rc=127 somewhere deeper.
  echo "lab-clock: REFUSED — interpreter $PY is missing or not executable (create $REPO/.venv, or set LAB_CLOCK_PY)" >&2
  exit 78   # EX_CONFIG
fi
PYTHONPATH="$REPO/src${PYTHONPATH:+:$PYTHONPATH}" exec "$PY" -m lab.clock "$@"
