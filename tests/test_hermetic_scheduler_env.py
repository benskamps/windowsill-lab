"""The suite must not inherit the campaign unit's scheduler knobs.

`lab selftest` runs pytest as a child of windowsill-campaign.service, whose
unit exports ``LAB_NEXT_SKIP=A05`` on loam. On 2026-11-30, the first night the
suite finished inside its timeout, six planner tests failed on that box only:
they assert what a box with no declared lane does, and the unit's environment
answered for them. conftest.py now strips the knobs for every test; this runs
the planner's A05 tests in a child pytest WITH the unit's env to prove it.
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_planner_tests_pass_under_the_campaign_units_environment():
    env = dict(os.environ, LAB_NEXT_SKIP="A05")
    proc = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider",
         "tests/test_planner.py::test_a05_gate_reasons",
         "tests/test_planner.py::test_hunt_candidate_scales_with_remaining_targets",
         "tests/test_planner_check.py::test_vocabulary_covers_everything_plan_turn_emits"],
        cwd=str(ROOT), env=env, capture_output=True, text=True, timeout=300)
    assert proc.returncode == 0, proc.stdout[-3000:] + proc.stderr[-2000:]
    assert "3 passed" in proc.stdout
