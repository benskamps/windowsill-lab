"""The campaign's seed reaches the run, and the receipt says whether it did.

campaign.sh hands `lab next --seed <1000+N> --device <dev>` every pass and its
header promised "a FRESH INDEPENDENT SEED each pass". Until 2026-12-01 the seed
landed only in the commit subject: the capability table listed A04 as seedless
although `lab a04 --seed` has existed since 2026-08-08, and no receipt recorded
which seed (if any) its run used, so a repeat receipt could not say whether it
was an independent sample.
"""
from __future__ import annotations

import json

import pytest

import lab.cli as cli
from lab import a04, curriculum, receipt


def _accepts(subcmd: str, option: str, value: str) -> bool | None:
    parse = getattr(cli, "_parse_" + subcmd.replace("-", "_"), None)
    if parse is None:
        return None                         # the subcommand takes no arguments
    try:
        parse([f"--{option}", value])
    except SystemExit:
        return False
    return True


@pytest.mark.parametrize("mid", sorted(curriculum.RUNNERS))
def test_the_capability_table_matches_what_each_runner_accepts(mid):
    """Every runner that parses --seed/--device gets the scheduler's, unless a
    named refusal says why not; a runner with no parser gets neither."""
    subcmd = curriculum.RUNNERS[mid]
    table = curriculum.RUNNER_SCHEDULER_OPTIONS.get(mid, frozenset())
    for option, value in (("seed", "1346"), ("device", "cpu")):
        accepted = _accepts(subcmd, option, value)
        if option == "seed" and mid in getattr(
                curriculum, "SCHEDULER_SEED_REFUSED", {"K02": "prefix"}):
            assert option not in table
            continue
        if accepted is None:
            assert option not in table, f"{mid} has no parser yet claims --{option}"
        else:
            assert (option in table) == accepted, (
                f"{mid} (`lab {subcmd}`) {'accepts' if accepted else 'rejects'} "
                f"--{option} but the scheduler table says the opposite")


def test_every_runner_is_listed_explicitly():
    """A missing key silently means 'no options'; the no-seed runners are named."""
    missing = set(curriculum.RUNNERS) - set(curriculum.RUNNER_SCHEDULER_OPTIONS)
    assert not missing, sorted(missing)


def test_a04_receives_the_campaign_seed():
    kept, dropped = curriculum.filter_scheduler_options(
        "A04", ["--seed", "1346", "--device", "cuda"])
    assert kept == ["--seed", "1346"]
    assert dropped == ["--device"]


def test_a04_report_names_the_sample_seed():
    result = a04.A04Result(sector=2, seed=1346)
    assert a04.to_report(result)["sample_seed"] == 1346


def test_scheduler_values_are_read_as_given():
    assert curriculum.scheduler_option_values(
        ["--seed", "1346", "--device", "cuda"]) == {"seed": 1346, "device": "cuda"}
    assert curriculum.scheduler_option_values(["--seed=7"]) == {"seed": 7}
    assert curriculum.scheduler_option_values(["--quick"]) == {}


# ── the receipt records the seed, applied or not ────────────────────────────

def _dispatch(monkeypatch, mid, argv):
    """Run `lab next` with a one-rung board and capture the scheduler block the
    receipt seam holds at dispatch time."""
    from lab import publish as publish_mod
    monkeypatch.setattr(curriculum, "ROTATION", (mid,))
    monkeypatch.setattr(cli, "_hunt_status_for_dispatch", lambda: None)
    monkeypatch.setattr(cli, "_unchanged_runs", lambda: {})
    monkeypatch.setattr(cli, "_planner_ledger", lambda: ([], {}))
    monkeypatch.setattr(cli, "_next_untried_input", lambda *a, **k: None)
    monkeypatch.setattr(publish_mod, "parse_milestones",
                        lambda _t: [{"id": mid, "status": "verified"}])
    seen = {}
    real_main = cli.main

    def fake_main(args=None):
        if args and args[0] == "next":
            return real_main(args)
        seen["argv"] = args
        seen["block"] = receipt.build_public_receipt(
            {"experiment": "x"})["public_receipt"].get("scheduler")
        return 0
    monkeypatch.setattr(cli, "main", fake_main)
    assert real_main(["next", *argv]) == 0
    return seen


def test_a_seeded_runner_gets_the_seed_and_the_receipt_says_so(monkeypatch):
    seen = _dispatch(monkeypatch, "M06", ["--seed", "1346", "--device", "cuda"])
    assert seen["argv"][:1] == ["m06"]
    assert "--seed" in seen["argv"] and "1346" in seen["argv"]
    assert seen["block"] == {"seed": 1346, "device": "cuda",
                             "seed_applied": True, "device_applied": True}


def test_a_seedless_runner_is_recorded_as_such_not_given_one(monkeypatch):
    seen = _dispatch(monkeypatch, "A07", ["--seed", "1346", "--device", "cuda"])
    assert seen["argv"] == ["a07"]
    assert seen["block"] == {"seed": 1346, "device": "cuda",
                             "seed_applied": False, "device_applied": False}


def test_the_seam_is_cleared_after_dispatch(monkeypatch):
    _dispatch(monkeypatch, "M06", ["--seed", "1346"])
    assert "scheduler" not in receipt.build_public_receipt(
        {"experiment": "x"})["public_receipt"]


def test_a_manual_next_without_scheduler_knobs_writes_no_block(monkeypatch):
    seen = _dispatch(monkeypatch, "M06", [])
    assert seen["block"] is None


def test_the_backfill_never_claims_this_turns_seed():
    receipt.set_scheduler_options({"seed": 1, "device": None,
                                   "seed_applied": True, "device_applied": False})
    try:
        with receipt.paused_planned_decision():
            body = json.loads(receipt.receipt_text({"experiment": "x"}))
        assert "scheduler" not in body["public_receipt"]
    finally:
        receipt.clear_scheduler_options()
