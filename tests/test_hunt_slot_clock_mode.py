"""The hunt slot driven by the lab clock (``LAB_HUNT_CLOCK=1``).

The clock owns the git side of a tick: ONE sync before the jobs, ONE commit
after them (docs/design/lab-clock.md). So in clock mode the slot keeps every
gate it has — the flock, the lane rule, the orphan rule, rc + receipt +
``check_a05: True`` — but does not pull, stage, commit, push or restore
pot.json; it reports its outcome on stdout for the clock's ledger instead.
``LAB_HUNT_PLAN=1`` is the clock's ``--plan`` probe: pick the sector, run
nothing, write nothing.
"""
from __future__ import annotations

import pytest

from tests.slot_harness import git, make_slot

CLOCK = {"LAB_HUNT_CLOCK": "1"}


@pytest.fixture
def slot(tmp_path):
    return make_slot(tmp_path)


def test_clock_mode_leaves_a_graded_receipt_for_the_clocks_one_commit(slot):
    head = git(slot.repo, "rev-parse", "HEAD")
    proc = slot.run("hunt-2026-12-01-s3.json", extra_env=CLOCK)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "clock-result: ran" in proc.stdout
    receipt = slot.repo / "reports/hunts/hunt-2026-12-01-s3.json"
    assert f"clock-receipt: {receipt}" in proc.stdout
    assert receipt.exists()
    assert git(slot.repo, "rev-parse", "HEAD") == head          # no commit
    assert git(slot.repo, "diff", "--cached", "--name-only") == ""  # nothing staged
    assert "reports/hunts/hunt-2026-12-01-s3.json" not in slot.pushed_files()
    # pot.json carries the runner's refreshed hunt block for the clock to stage.
    assert "pot.json" in git(slot.repo, "diff", "--name-only")


def test_clock_mode_passes_the_clipped_budget_to_the_runner(slot):
    slot.run("hunt-2026-12-01-s3.json", extra_env={**CLOCK, "LAB_HUNT_MINUTES": "37"})
    argv = slot.runner_argv()
    assert argv[argv.index("--minutes") + 1] == "37"


def test_clock_mode_reports_a_budget_stop_as_ran_no_receipt(slot):
    proc = slot.run("x.json", no_receipt=True, budget_wall=True, extra_env=CLOCK)
    assert proc.returncode == 0
    assert "clock-result: ran-no-receipt" in proc.stdout
    assert "clock-receipt:" not in proc.stdout


def test_clock_mode_reports_an_ungraded_run_as_ran_no_receipt(slot):
    proc = slot.run("hunt-2026-12-01-s3.json", grade="None", extra_env=CLOCK)
    assert "clock-result: ran-no-receipt" in proc.stdout
    assert not (slot.repo / "reports/hunts/hunt-2026-12-01-s3.json").exists()


def test_clock_mode_reports_a_crash_as_failed(slot):
    proc = slot.run("hunt-2026-12-01-s3.json", crash_after_receipt=True, extra_env=CLOCK)
    assert proc.returncode != 0
    assert "clock-result: failed" in proc.stdout


def test_plan_mode_picks_the_sector_and_writes_nothing(slot):
    before = sorted(p.name for p in slot.lab.iterdir())
    proc = slot.run("x.json", extra_env={"LAB_HUNT_PLAN": "1"})
    assert proc.returncode == 0
    assert "clock-plan: sector 3" in proc.stdout
    assert not slot.hunt_ran()
    assert sorted(p.name for p in slot.lab.iterdir()) == before   # no lock, no log
