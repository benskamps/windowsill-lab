#!/usr/bin/env bash
# The deep lane, wrapped so it cannot halt the physics lane.
#
# THE DEADLOCK IT FIXES (measured 2026-08-27/28, cost ~18h and 3 campaign passes):
#   deep lane runs `lab.cli <job>` -> the job writes its receipt AND regenerates
#   tracked artifacts (reports/index.html, reports/latest.html, pot.json)
#   -> campaign.sh refuses to run against a dirty TRACKED tree
#   -> but only the campaign commits
#   -> so nothing ever cleans it, and the refusal is permanent.
#
# This is the 2026-08-18 shape (survey lane halts physics lane) with a different
# lane in the driving seat, and it is Class 1 in the estate's own taxonomy.
#
# THE FIX is the one the hunt lane already uses (`restore_pot()`): the deep lane
# has no business owning generated aggregates. Its product is the RECEIPT, which
# is untracked and which the campaign stages on its next pass — and an untracked
# file does not trip the guard. So: run the job, then put every tracked generated
# artifact back exactly as it was, and leave the receipt for the publisher.
set -uo pipefail
REPO="${LAB_REPO:-$HOME/projects/windowsill-lab}"
PY="${LAB_PY:-$REPO/.venv/bin/python}"
cd "$REPO" || exit 1

# Generated aggregates the deep lane must never leave dirty. Each is a pure
# function of committed receipts and is republished by the campaign every pass.
GENERATED=(pot.json reports/index.html reports/latest.html)

restore() {
  local rc=$?
  for f in "${GENERATED[@]}"; do
    [ -e "$f" ] && git checkout -- "$f" 2>/dev/null
  done
  local dirty
  dirty=$(git status --porcelain --untracked-files=no | wc -l)
  if [ "$dirty" -ne 0 ]; then
    echo "deep-slot: WARNING tracked files still dirty after restore:" >&2
    git status --porcelain --untracked-files=no >&2
  else
    echo "deep-slot: tracked tree clean; receipts left untracked for the campaign"
  fi
  return $rc
}
trap restore EXIT

"$PY" -m lab.cli deep
