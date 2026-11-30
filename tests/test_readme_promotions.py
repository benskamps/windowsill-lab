"""README's "most recent promotion" line must match pot.json.

The README names the latest green leaves in prose. Nothing generated it, so it
said "M18 and A04" (2026-08-14) through two later promotion days (A02/A07/P01 on
2026-10-08, K04/C05 on 2026-11-30). The source of truth is the dated promotion
line inside each verified milestone's ``result`` in pot.json — the same
``promoted|reviewed YYYY-MM-DD`` record ``checks.audit_promotions`` reads.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

from lab.checks import _PROMOTION_RE

ROOT = Path(__file__).resolve().parent.parent
_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
_README_LINE = re.compile(r"The most recent \((\d{4}-\d{2}-\d{2})\):\s+([^.]+)\.")


def latest_promotions(milestones: list[dict]) -> tuple[str, list[str]]:
    """(newest promotion date, ids promoted that day in ladder order)."""
    dated: list[tuple[str, str]] = []
    for m in milestones:
        if (m or {}).get("status") != "verified":
            continue
        days = [_DATE.search(hit.group(0)).group(0)
                for hit in _PROMOTION_RE.finditer(str(m.get("result") or ""))]
        if days:
            dated.append((max(days), str(m["id"])))
    assert dated, "no verified milestone carries a dated promotion line"
    newest = max(d for d, _ in dated)
    return newest, [mid for d, mid in dated if d == newest]


def _named(ids: list[str]) -> str:
    return ids[0] if len(ids) == 1 else ", ".join(ids[:-1]) + " and " + ids[-1]


def test_latest_promotions_reads_the_dated_line():
    ms = [{"id": "X01", "status": "verified", "result": "promoted 2026-01-02 — ok"},
          {"id": "X02", "status": "verified", "result": "reviewed 2026-03-04"},
          {"id": "X03", "status": "verified", "result": "x; promoted 2026-03-04"},
          {"id": "X04", "status": "review", "result": "promoted 2027-01-01"},
          {"id": "X05", "status": "verified", "result": "machine gate passed"}]
    assert latest_promotions(ms) == ("2026-03-04", ["X02", "X03"])
    assert _named(["A"]) == "A" and _named(["A", "B", "C"]) == "A, B and C"


def test_readme_names_the_most_recent_promotions():
    pot = json.loads((ROOT / "pot.json").read_text(encoding="utf-8"))
    date, ids = latest_promotions(pot["milestones"])
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    hits = _README_LINE.findall(" ".join(readme.split()))
    assert len(hits) == 1, "README should carry exactly one 'The most recent (DATE): …' line"
    want = (date, _named(ids))
    assert hits[0] == want, (
        f"README says the most recent promotion is {hits[0]}, pot.json says "
        f"{want}: update the line under '## The garden'")
