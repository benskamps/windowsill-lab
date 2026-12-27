"""Is the lab alive? The outside check behind ``.github/workflows/freshness.yml``.

    python -m lab.freshness        print the verdict; exit 1 when it is stale

Consumer: the "windowsill feed stale" issue. Until 2026-12-27 the alarm read only
``pot.json``'s stamp, which moves when an experiment runs. Since 2026-12-01 a lab
with nothing new to measure rests, so the alarm fired every six hours for two
weeks at a clock that was healthy. It now asks two questions of the commit:

1. Did the campaign step last succeed recently? The clock stamps
   ``reports/clock.json`` on every commit it makes, and the daily selftest makes
   one even on a resting day. "ran" and "rest" both count; a crashed planner does
   not, however many selftests land around it.
2. Does the feed carry the newest run? A run receipt newer than ``pot.json`` means
   the publish step broke, which a live clock would otherwise hide.

Anything unreadable is stale, by name. Stdlib only: the workflow installs nothing.
"""
from __future__ import annotations

import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

from .clock import CLOCK_STAMP

#: A resting lab commits once a day, at the 21:00 tick, and a selftest that hits its
#: own one-hour limit lands an hour late. 24 h + that hour + slack.
CLOCK_LIMIT_H = 30.0
#: Without a clock stamp only a run proves life: 2x the 6 h schedule + 1 h slack.
FEED_LIMIT_H = 13.0
#: One tick writes the receipt and the feed in the same commit, minutes apart.
FEED_LAG_H = 1.0


def _stamp(value: object) -> datetime:
    ts = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    return ts if ts.tzinfo else ts.replace(tzinfo=timezone.utc)


def _hours(later: datetime, earlier: datetime) -> float:
    return (later - earlier).total_seconds() / 3600.0


def newest_run(receipts: Path) -> datetime | None:
    stamps = []
    for path in receipts.glob("run-*.json"):
        try:
            stamps.append(_stamp(json.loads(path.read_text(encoding="utf-8"))["generated_at"]))
        except (OSError, ValueError, KeyError, TypeError):
            continue    # the oldest receipts predate the field; CI grades receipts
    return max(stamps, default=None)


def grade(root: Path, now: datetime) -> tuple[bool, str]:
    """(alive, one line saying why)."""
    try:
        fed = _stamp(json.loads((root / "pot.json").read_text(encoding="utf-8"))["updated"])
    except Exception as exc:  # noqa: BLE001 — a named failure, never a silent pass
        return False, f"pot.json `updated` stamp unreadable: {exc!r}"
    run = newest_run(root / "reports" / "receipts")
    if run is not None and _hours(run, fed) > FEED_LAG_H:
        return False, (f"the feed is behind its own receipts: newest run {run.isoformat()}, "
                       f"pot.json updated {fed.isoformat()}")

    path = root / CLOCK_STAMP
    if not path.exists():
        age = _hours(now, fed)
        return age <= FEED_LIMIT_H, (f"no {CLOCK_STAMP} yet; pot.json updated {age:.1f}h ago "
                                     f"(threshold {FEED_LIMIT_H:g}h)")
    try:
        campaign = json.loads(path.read_text(encoding="utf-8"))["campaign"]
        ok_at, how = _stamp(campaign["last_ok_at"]), campaign["last_ok"]
    except Exception as exc:  # noqa: BLE001
        return False, f"{CLOCK_STAMP} unreadable: {exc!r}"
    age = _hours(now, ok_at)
    if age < -FEED_LAG_H:
        return False, f"{CLOCK_STAMP} is stamped {-age:.1f}h in the future"
    said = "rested, nothing new to run" if how == "rest" else "ran an experiment"
    return age <= CLOCK_LIMIT_H, (
        f"the lab last looked for work {age:.1f}h ago and {said} (threshold {CLOCK_LIMIT_H:g}h); "
        f"last feed update {_hours(now, fed):.1f}h ago")


def main() -> int:
    alive, detail = grade(Path.cwd(), datetime.now(timezone.utc))
    print(detail if alive else f"::error::feed stale: {detail}")
    if os.environ.get("GITHUB_OUTPUT"):
        with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as out:
            print(f"detail={detail}", file=out)
    return 0 if alive else 1


if __name__ == "__main__":
    sys.exit(main())
