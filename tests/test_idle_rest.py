"""Idle means rest: a canaries-only board runs at most one canary per local day.

Planner v5 computed ``frontier_idle`` for exactly this case and then ran the
top canary anyway, every pass. On 2026-12-01 passes 343-345 published A07, A02
and M06 back to back, each receipt saying ``frontier_idle: true``. The rule
now: when every candidate is a verified canary and a scheduled canary already
ran today (local), ``lab next`` runs nothing, exits 0, writes the campaign's
idle marker with the decision record, and publishes nothing. Anything that is
not a canary (open frontier, prereg-due, never-run, null-retry, the hunt)
always runs.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import pytest

import lab.cli as cli
from lab import curriculum

NOW = datetime(2026, 12, 1, 20, 0, tzinfo=timezone.utc)   # 15:00 EST
EST = timezone(timedelta(hours=-5))
IDLE = {"frontier_idle": True}


# ── the pure rule ────────────────────────────────────────────────────────────

def test_the_first_canary_of_the_day_runs():
    assert curriculum.canary_rest_reason(IDLE, [], now=NOW, tz=EST) is None


def test_a_second_canary_on_the_same_local_day_rests():
    ran = [(NOW - timedelta(hours=6)).isoformat()]          # 09:00 EST today
    reason = curriculum.canary_rest_reason(IDLE, ran, now=NOW, tz=EST)
    assert reason is not None and "resting" in reason
    assert "2026-12-01" in reason


def test_the_budget_is_the_local_day_not_the_utc_day():
    """02:00Z on 12-01 is 21:00 EST on 11-30: yesterday's canary, locally."""
    ran = ["2026-12-01T02:00:00+00:00"]
    assert curriculum.canary_rest_reason(IDLE, ran, now=NOW, tz=EST) is None


def test_a_board_with_anything_but_canaries_never_rests():
    ran = [(NOW - timedelta(hours=1)).isoformat()] * 5
    assert curriculum.canary_rest_reason(
        {"frontier_idle": False}, ran, now=NOW, tz=EST) is None
    assert curriculum.canary_rest_reason({}, ran, now=NOW, tz=EST) is None


def test_an_unreadable_stamp_counts_for_nothing():
    assert curriculum.canary_rest_reason(
        IDLE, ["not a stamp"], now=NOW, tz=EST) is None


# ── `lab next` end to end, on a fixture board ───────────────────────────────

@pytest.fixture
def board(monkeypatch, tmp_path):
    """Two verified rungs, both with receipts, nothing gated: a canaries-only
    board unless a test changes a status."""
    from lab import publish as publish_mod
    statuses = {"M01": "verified", "M02": "verified"}
    monkeypatch.setattr(curriculum, "ROTATION", ("M01", "M02"))
    monkeypatch.setattr(cli, "_hunt_status_for_dispatch", lambda: None)
    monkeypatch.setattr(cli, "_unchanged_runs", lambda: {})
    monkeypatch.setattr(
        publish_mod, "parse_milestones",
        lambda _t: [{"id": m, "status": s} for m, s in statuses.items()])
    records = [("2026-11-20T08:00:00+00:00", "M01"),
               ("2026-11-21T08:00:00+00:00", "M02")]
    monkeypatch.setattr(cli, "_planner_ledger", lambda: (records, {}))
    stamps: list[str] = []
    monkeypatch.setattr(cli, "_scheduled_canary_stamps", lambda: list(stamps),
                        raising=False)
    dispatched: list = []
    real_main = cli.main
    monkeypatch.setattr(
        cli, "main",
        lambda argv=None: (dispatched.append(argv) or 0)
        if argv and argv[0] != "next" else real_main(argv))
    marker = tmp_path / "next.idle"
    monkeypatch.setenv("LAB_NEXT_IDLE_FILE", str(marker))

    class Board:
        pass
    b = Board()
    b.statuses, b.stamps, b.dispatched, b.marker = statuses, stamps, dispatched, marker
    b.run = lambda *extra: real_main(["next", *extra])
    return b


def test_next_runs_the_days_first_canary(board, capsys):
    assert board.run() == 0
    assert board.dispatched and board.dispatched[0][0] in ("run", "m02")
    assert not board.marker.exists()


def test_next_rests_once_todays_canary_ran(board, capsys):
    board.stamps.append(datetime.now(timezone.utc).isoformat())
    assert board.run("--seed", "1346", "--device", "cuda") == 0
    out = capsys.readouterr().out
    assert board.dispatched == [], "a rest turn dispatched a run"
    assert "nothing to run" in out and "resting" in out
    reason, record = board.marker.read_text(encoding="utf-8").splitlines()
    assert "resting" in reason
    decision = json.loads(record)
    assert decision["frontier_idle"] is True
    assert "resting" in decision["rest"]
    assert decision["chosen"] in ("M01", "M02")          # the board is disclosed


def test_a_dry_rest_declares_nothing(board, capsys):
    board.stamps.append(datetime.now(timezone.utc).isoformat())
    assert board.run("--dry-run") == 0
    assert not board.marker.exists() and board.dispatched == []


@pytest.mark.parametrize("status", ["open", "null"])
def test_frontier_and_null_retry_always_run(board, capsys, status):
    """An open milestone or a kept null on the board is not idle: it runs even
    after today's canary."""
    board.statuses["M02"] = status
    board.stamps.append(datetime.now(timezone.utc).isoformat())
    assert board.run() == 0
    assert board.dispatched, capsys.readouterr().out
    assert not board.marker.exists()


def test_a_never_run_rung_always_runs(board, capsys, monkeypatch):
    monkeypatch.setattr(curriculum, "ROTATION", ("M01", "M02", "M03"))
    board.statuses["M03"] = "verified"
    board.stamps.append(datetime.now(timezone.utc).isoformat())
    assert board.run() == 0
    assert board.dispatched and board.dispatched[0][0] == "m03"


def test_a_due_prereg_always_runs(board, capsys, monkeypatch):
    monkeypatch.setattr(cli, "_prereg_due", lambda: ["M05-HEX"])
    board.stamps.append(datetime.now(timezone.utc).isoformat())
    assert board.run() == 0
    assert board.dispatched and board.dispatched[0][0] == "m05-hex"


# ── which receipts spend the day's budget ────────────────────────────────────

def _receipt(receipts, stem, stamp, chosen=None, cls=None):
    body = {"generated_at": stamp, "public_receipt": {}}
    if chosen is not None:
        body["public_receipt"]["planned"] = {
            "planner": "v5", "chosen": chosen, "reason": "x",
            "scoreboard": [{"mid": chosen, "cls": cls, "score": 0.1},
                           {"mid": "ZZZ", "cls": "verified-canary", "score": 0.0}]}
    (receipts / f"run-{stem}.json").write_text(json.dumps(body), encoding="utf-8")


def test_only_scheduled_canaries_spend_the_budget(monkeypatch, tmp_path):
    from lab import publish as publish_mod
    receipts = tmp_path / "receipts"
    receipts.mkdir()
    monkeypatch.setattr(publish_mod, "RECEIPTS_DIR", receipts)
    today = datetime.now().date().isoformat()
    old = (datetime.now().date() - timedelta(days=30)).isoformat()
    _receipt(receipts, f"{today}-0300-a07", f"{today}T08:00:00+00:00",
             "A07", "verified-canary")
    _receipt(receipts, f"{today}-0900-c03", f"{today}T14:00:00+00:00",
             "C03", "open-frontier")
    _receipt(receipts, f"{today}-1000-m12", f"{today}T15:00:00+00:00")  # manual
    _receipt(receipts, f"{old}-0300-m06", f"{old}T08:00:00+00:00",
             "M06", "verified-canary")
    assert cli._scheduled_canary_stamps() == [f"{today}T08:00:00+00:00"]
