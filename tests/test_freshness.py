"""The outside alarm: resting is green, a dead or broken lab is red."""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from lab import freshness

NOW = datetime(2026, 12, 27, 6, 17, tzinfo=timezone.utc)
ROOT = Path(__file__).resolve().parents[1]


def ago(hours: float) -> str:
    return (NOW - timedelta(hours=hours)).isoformat()


@pytest.fixture
def repo(tmp_path):
    def make(feed=300.0, run=300.0, clock=9.0, how="rest", latest="rest"):
        (tmp_path / "reports/receipts").mkdir(parents=True, exist_ok=True)
        (tmp_path / "pot.json").write_text(json.dumps({"updated": ago(feed)}))
        (tmp_path / "reports/receipts/run-2026-12-14-0336-m02.json").write_text(
            json.dumps({"generated_at": ago(run)}))
        if clock is not None:
            (tmp_path / "reports/clock.json").write_text(json.dumps(
                {"campaign": {"latest": latest, "last_ok_at": ago(clock), "last_ok": how}}))
        return tmp_path
    return make


def test_a_resting_lab_is_alive(repo):
    alive, why = freshness.grade(repo(), NOW)
    assert alive and "rested" in why


def test_a_dead_clock_is_stale(repo):
    alive, why = freshness.grade(repo(clock=31), NOW)
    assert not alive and "31.0h" in why


def test_a_crashing_planner_is_stale_even_while_selftests_keep_landing(repo):
    """The stamp file is fresh; its last success is not."""
    assert not freshness.grade(repo(clock=48, latest="failed"), NOW)[0]


def test_a_run_the_feed_never_published_is_stale(repo):
    alive, why = freshness.grade(repo(feed=300, run=8, clock=8, how="ran"), NOW)
    assert not alive and "behind its own receipts" in why


def test_without_a_clock_stamp_the_old_rule_holds(repo):
    assert freshness.grade(repo(feed=12, run=12, clock=None), NOW)[0]
    assert not freshness.grade(repo(feed=14, run=14, clock=None), NOW)[0]


@pytest.mark.parametrize("name", ["pot.json", "reports/clock.json"])
def test_an_unreadable_stamp_is_stale_by_name(repo, name):
    root = repo()
    (root / name).write_text("{}")
    alive, why = freshness.grade(root, NOW)
    assert not alive and name in why and "unreadable" in why


def test_a_campaign_that_never_succeeded_is_stale(repo):
    root = repo()
    (root / "reports/clock.json").write_text(json.dumps(
        {"campaign": {"latest": "failed", "last_ok_at": None, "last_ok": None}}))
    assert not freshness.grade(root, NOW)[0]


def test_a_stamp_from_the_future_is_not_proof_of_life(repo):
    assert not freshness.grade(repo(clock=-5), NOW)[0]


def test_the_workflow_runs_this_check():
    text = (ROOT / ".github/workflows/freshness.yml").read_text(encoding="utf-8")
    assert "PYTHONPATH=src python -m lab.freshness" in text
