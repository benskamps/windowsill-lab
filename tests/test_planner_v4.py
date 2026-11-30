"""Planner v4: settled nulls saturate, and a pre-registered run gets its turn.

The stall this answers (2026-11-30): from 11/22 to 11/30 the campaign ran
C03, C03, C03, A03 on loop. C03 (open frontier, 8.0) hit the repeat cap every
third turn, and the turn always went to A03, a settled null. A v2 null kept a
flat NULL_RETRY_VALUE = 3.0 forever, so it outranked every canary (ceiling
1/(1+n) <= 0.5) on every benched turn: 7 identical A03 nulls in 7 days. And
`lab m05-hex`, the run the 2026-11-29 M05 prereg grades, was not reachable
from the scheduler at all: RUNNERS maps M05 to `m05` (triangular) only.

Every new check below records the break that turned it red (the "could it
have failed" rule), in its docstring under "Seen red".

Torch-free: plan_turn and prereg_due are pure; the cli test stubs dispatch the
way tests/test_planner.py does.
"""
import json
from datetime import datetime, timedelta, timezone

import pytest

import lab.cli as cli
from lab import curriculum
from lab.checks import check_planned_decision
from lab.curriculum import (
    NULL_RETRY_VALUE,
    PREREG_DUE_VALUE,
    PREREG_RUNS,
    plan_turn,
)
# Captured at import (collection) time, before the suite-wide autouse pin in
# the root conftest.py replaces curriculum.prereg_due with an always-empty stub.
from lab.curriculum import prereg_due as real_prereg_due
import lab.receipt as receipt_mod

NOW = datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc)
ANCHOR = PREREG_RUNS["M05-HEX"]["registered_at"]


@pytest.fixture(autouse=True)
def _no_camera(monkeypatch):
    monkeypatch.delenv("WINDOWSILL_I01_FRAMES", raising=False)
    monkeypatch.delenv("LAB_I01_CAMERA", raising=False)


def _stamp(dt):
    return dt.isoformat()


# ── the registry is the prereg file's twin ───────────────────────────────────

def test_m05_hex_entry_matches_its_committed_prereg():
    """The registry entry must point at a prereg file that exists and names
    the same command and experiment tag, and the dispatched command must be a
    real `lab` subcommand. Seen red: pointing `prereg` at a misspelled path,
    and setting command to "m05hex", each failed this test."""
    from lab import publish as publish_mod
    entry = PREREG_RUNS["M05-HEX"]
    path = publish_mod.REPO_ROOT / entry["prereg"]
    assert path.exists(), path
    text = path.read_text(encoding="utf-8")
    assert f"lab {entry['command']}" in text
    assert entry["experiment"] in text
    assert f'"{entry["command"]}"' in (
        publish_mod.REPO_ROOT / "src" / "lab" / "cli.py").read_text(
            encoding="utf-8")
    # The prereg pins seed 42 and the shipped defaults: no scheduler seed.
    assert "seed" not in entry["scheduler_options"]


# ── prereg_due: due until the graded receipt lands, then retired ─────────────

def test_prereg_is_due_until_a_matching_receipt_lands_after_the_anchor():
    """Seen red: replacing `dt > anchor` with `True` (any hexagonal receipt
    retires it, including the 2026-08-11 one the prereg says cannot count)
    failed the first assert; dropping the experiment comparison failed the
    triangular case."""
    before = ("2026-08-11T23:41:00+00:00", "M05-hexagonal")  # the old one
    tri_after = ("2026-12-01T09:00:00+00:00", "M05-triangular")
    hex_after = ("2026-12-01T09:00:00+00:00", "M05-hexagonal")
    assert real_prereg_due([before]) == ["M05-HEX"]
    assert real_prereg_due([before, tri_after]) == ["M05-HEX"]
    assert real_prereg_due([before, tri_after, hex_after]) == []


def test_a_receipt_stamped_exactly_at_the_anchor_does_not_count():
    """Strictly after. Seen red with `>=`."""
    assert real_prereg_due([(ANCHOR, "M05-hexagonal")]) == ["M05-HEX"]


def test_an_unreadable_stamp_keeps_the_prereg_due():
    """When it cannot see, it says due. Seen red: treating an unparseable
    stamp as landed (`dt is None or dt > anchor`)."""
    assert real_prereg_due([("not-a-date", "M05-hexagonal")]) == ["M05-HEX"]


def test_prereg_due_reads_the_committed_ledger_today():
    """Liveness on the real tree. Until 2026-11-30 no hexagonal receipt was
    stamped after the prereg, so M05-HEX was due. Campaign pass 341 landed the
    graded run, reports/receipts/run-2026-11-30-1500-m05.json (M05-hexagonal,
    generated_at 2026-11-30T20:00:44Z), and the test flipped exactly as this
    docstring said it would: the prereg is no longer due. The positive control
    below still proves the reader can see hexagonal receipts at all."""
    from lab import publish as publish_mod
    pairs = []
    for path in sorted(publish_mod.RECEIPTS_DIR.glob("run-*-m05.json")):
        data = json.loads(path.read_text(encoding="utf-8"))
        pairs.append((data.get("generated_at"), data.get("experiment")))
    assert ("M05-hexagonal" in {e for _s, e in pairs}), "positive control"
    assert ("2026-11-30T20:00:44.366949+00:00", "M05-hexagonal") in pairs
    assert real_prereg_due(pairs) == []


# ── plan_turn: the prereg candidate ──────────────────────────────────────────

def test_a_due_prereg_is_picked_over_the_frontier_and_names_its_class(
        monkeypatch):
    """Seen red: before v4 plan_turn had no prereg_due parameter (TypeError);
    with the candidate appended at rank 99 instead of -3 it lost the 8.0 tie
    to the open frontier."""
    monkeypatch.setattr(curriculum, "ROTATION", ("M03", "M04"))
    statuses = {"M12": "open", "M03": "verified", "M04": "verified"}
    pick, decision = plan_turn([], statuses, now=NOW, prereg_due=["M05-HEX"])
    assert pick == "M05-HEX"
    top = decision["scoreboard"][0]
    assert top["cls"] == "prereg-due" and top["value"] == PREREG_DUE_VALUE


def test_a_retired_prereg_never_appears(monkeypatch):
    monkeypatch.setattr(curriculum, "ROTATION", ("M03",))
    _pick, decision = plan_turn([], {"M03": "verified"}, now=NOW,
                                prereg_due=[])
    assert all(e["mid"] != "M05-HEX" for e in decision["scoreboard"])


def test_a_prereg_respects_its_milestones_gate(monkeypatch):
    """Lane ownership / hardware gates apply to the prereg's milestone.
    Seen red: skipping the hardware_gate_reason call let a gated M05 run."""
    monkeypatch.setattr(curriculum, "ROTATION", ("M03",))
    monkeypatch.setattr(
        curriculum, "hardware_gate_reason",
        lambda m: "owned by the other box" if m == "M05" else None)
    pick, decision = plan_turn([], {"M03": "verified"}, now=NOW,
                               prereg_due=["M05-HEX"])
    assert pick == "M03"
    assert ("M05-HEX", "owned by the other box") in decision["skips"]


def test_an_unregistered_prereg_id_is_a_named_skip(monkeypatch):
    monkeypatch.setattr(curriculum, "ROTATION", ("M03",))
    pick, decision = plan_turn([], {"M03": "verified"}, now=NOW,
                               prereg_due=["Z99-NOPE"])
    assert pick == "M03"
    assert any(m == "Z99-NOPE" for m, _r in decision["skips"])


# ── null saturation: the A03 carousel ────────────────────────────────────────

def test_null_retry_saturates_with_its_own_receipts(monkeypatch):
    """Seen red: with the v2 flat value (no `/ (1 + prior)`) both nulls score
    3.0 and the assert on the ratio fails."""
    monkeypatch.setattr(curriculum, "ROTATION", ("M03", "M04", "M06"))
    old = NOW - timedelta(days=30)
    records = [(_stamp(old), "M03")]
    records += [(_stamp(old + timedelta(hours=i)), "M04") for i in range(30)]
    records += [(_stamp(NOW - timedelta(days=1)), "M06")]  # holds the head
    statuses = {"M03": "null", "M04": "null", "M06": "verified"}
    _pick, decision = plan_turn(records, statuses, now=NOW)
    by_mid = {e["mid"]: e for e in decision["scoreboard"]}
    assert by_mid["M03"]["value"] == pytest.approx(NULL_RETRY_VALUE / 2)
    assert by_mid["M04"]["value"] == pytest.approx(NULL_RETRY_VALUE / 31,
                                                   abs=1e-4)


def test_a_benched_frontier_no_longer_hands_every_turn_to_one_null(
        monkeypatch):
    """The 11/22-11/30 replay in miniature: an open frontier, a null with a
    long history, and verified canaries. Under v2 the null took EVERY turn the
    frontier was capped (the C03,C03,C03,A03 loop); under v4 those turns go to
    the canaries. Seen red: with the v2 flat null value the null was picked
    5 times in 20 passes."""
    monkeypatch.setattr(curriculum, "ROTATION", ("A03", "C05", "K04", "A07"))
    old = NOW - timedelta(days=60)
    records = [(_stamp(old + timedelta(hours=i)), "A03") for i in range(30)]
    for j, mid in enumerate(("C05", "K04", "A07")):
        records.append((_stamp(old + timedelta(days=10, hours=j)), mid))
    statuses = {"M12": "open", "A03": "null", "C05": "verified",
                "K04": "verified", "A07": "verified"}
    picks = []
    now = NOW
    for _ in range(20):
        pick, _d = plan_turn(records, statuses, now=now)
        picks.append(pick)
        records.append((_stamp(now), pick))
        now += timedelta(hours=6)
    assert picks.count("A03") == 0, picks
    benched = [p for p in picks if p != "M12"]
    assert len(set(benched)) >= 3, picks


# ── the audit learns v4 law ──────────────────────────────────────────────────

def _scheduled_receipt(decision, generated_at):
    receipt_mod.set_planned_decision(decision)
    try:
        receipt = receipt_mod.build_public_receipt(
            {"experiment": "x", "generated_at": _stamp(generated_at)})
    finally:
        receipt_mod.clear_planned_decision()
    return json.loads(json.dumps(receipt))


def test_an_honest_v4_prereg_block_reconciles(monkeypatch):
    """Seen red: without 'prereg-due' in checks._PLANNED_BASE_VALUE the block
    graded False ('outside the v1 vocabulary')."""
    monkeypatch.setattr(curriculum, "ROTATION", ("M03",))
    records = [(_stamp(NOW - timedelta(days=9)), "M03")]
    _pick, decision = plan_turn(records, {"M03": "verified"}, now=NOW,
                                prereg_due=["M05-HEX"])
    receipt = _scheduled_receipt(decision, NOW + timedelta(minutes=5))
    ok, detail = check_planned_decision(receipt, records)
    assert ok is True, detail


def test_prereg_class_on_an_unregistered_mid_is_a_fabrication(monkeypatch):
    """A canary relabelled 'prereg-due' with a score under every ceiling (1.0,
    and M03 at the ledger head halves 8.0 to 4.0), so only the registry
    binding can refuse it. Seen red: without the PREREG_RUNS binding in
    check_planned_decision this graded True (an earlier draft relabelled at
    8.0 and was caught by the repeat ceiling instead, so it proved nothing
    about the binding; the mutation pass caught that)."""
    monkeypatch.setattr(curriculum, "ROTATION", ("M03",))
    records = [(_stamp(NOW - timedelta(days=9)), "M03")]
    _pick, decision = plan_turn(records, {"M03": "verified"}, now=NOW)
    receipt = _scheduled_receipt(decision, NOW + timedelta(minutes=5))
    entry = receipt["public_receipt"]["planned"]["scoreboard"][0]
    entry["cls"], entry["score"] = "prereg-due", 1.0
    ok, detail = check_planned_decision(receipt, records)
    assert ok is False and "registered PREREG_RUNS" in detail, detail


def test_a_null_score_above_its_saturated_ceiling_is_a_fabrication(
        monkeypatch):
    """The checker re-derives null saturation. Seen red: with the v2 flat
    NULL_RETRY_VALUE ceiling, a null with 30 prior receipts claiming 2.9
    graded True."""
    monkeypatch.setattr(curriculum, "ROTATION", ("M03", "M04"))
    old = NOW - timedelta(days=60)
    records = [(_stamp(old + timedelta(hours=i)), "M04") for i in range(30)]
    records.append((_stamp(NOW - timedelta(days=9)), "M03"))
    _pick, decision = plan_turn(records, {"M03": "verified", "M04": "null"},
                                now=NOW)
    receipt = _scheduled_receipt(decision, NOW + timedelta(minutes=5))
    board = receipt["public_receipt"]["planned"]["scoreboard"]
    ok, detail = check_planned_decision(receipt, records)
    assert ok is True, detail                       # the honest block passes
    null = next(e for e in board if e["mid"] == "M04")
    null["score"] = 2.9
    board.sort(key=lambda e: -e["score"])
    receipt["public_receipt"]["planned"]["chosen"] = "M04"
    ok, detail = check_planned_decision(receipt, records)
    assert ok is False and "ceiling" in detail


# ── cli: the prereg dispatches its own command, its own options ──────────────

def test_next_dispatches_the_prereg_command_without_the_scheduler_seed(
        monkeypatch, capsys, tmp_path):
    """Seen red: before v4 the dry run said `lab m03` (m05-hex unreachable);
    filtering options by the milestone id M05 kept `--seed 1340`, which the
    prereg forbids."""
    from lab import publish as publish_mod
    monkeypatch.setattr(curriculum, "prereg_due", real_prereg_due)
    monkeypatch.setattr(cli, "LAB_HOME", tmp_path / "lab-home")
    (tmp_path / "lab-home").mkdir()
    monkeypatch.setattr(cli, "_hunt_status", lambda: None)
    monkeypatch.setattr(publish_mod, "parse_milestones", lambda _text: [
        {"id": "M99", "status": "open"}])
    receipts = tmp_path / "receipts"
    receipts.mkdir()
    (receipts / "run-2026-08-01-2336-m02.json").write_text(
        json.dumps({"generated_at": "2026-08-01T00:10:00+00:00"}),
        encoding="utf-8")
    monkeypatch.setattr(publish_mod, "RECEIPTS_DIR", receipts)
    rc = cli.main(["next", "--dry-run", "--seed", "1340", "--device", "cpu"])
    out = capsys.readouterr().out
    assert rc == 0
    assert "would run `lab m05-hex`" in out, out
    assert "prereg-due" in out and "2026-11-29-m05.md" in out
    assert "ignored unsupported scheduler option(s): --seed" in out

    # …and once the graded receipt lands, the turn goes back to the planner.
    (receipts / "run-2026-12-01-0900-m05.json").write_text(json.dumps({
        "generated_at": "2026-12-01T09:00:00+00:00",
        "experiment": "M05-hexagonal"}), encoding="utf-8")
    rc = cli.main(["next", "--dry-run", "--seed", "1340"])
    out = capsys.readouterr().out
    assert rc == 0
    assert "m05-hex" not in out.split("lab next →")[-1], out
