"""The hunt lane picks its own work and never re-runs a finished unit.

Ben's DCR, 2026-11-30, verbatim: "windowsill can be reinabled if and only if, it
picks and runs atonomusly without re-running anything". These tests are the
proof that condition is held to, one failure mode per test, each named after the
way it would have broken. Every one was seen RED against the break named in its
docstring before it was committed (recorded in the PR body).

The unit of work has two grains, and both are guarded:

* a TARGET (one TIC) — excluded once searched, by ``prior_targets()``
  (scripts/a05_hunt.py) feeding ``a05.hunt_slice``'s pool filter;
* a SLICE (one hunt id / checkpoint) — resumed while open, never once finished,
  by ``find_checkpoint`` / ``is_retired``.

What is deliberately NOT a re-run, and stays allowed: resuming an open checkpoint
after a crash or the soft budget (finished rows are inherited, only the rest run);
re-attempting a target whose row is ``error:*`` (an outage is not a search —
tests/test_a05_hunt_script.py pins that); and the calibration recovery targets
``a04.RECOVERY_TARGETS``, which every slice re-searches on purpose as its positive
control and which never count against the slice.
"""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

from lab import a04, a05
from tests.slot_harness import make_slot

ROOT = Path(__file__).resolve().parents[1]


def _load_script():
    spec = importlib.util.spec_from_file_location(
        "a05_hunt_never_reruns", ROOT / "scripts" / "a05_hunt.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture
def hunt(tmp_path, monkeypatch):
    mod = _load_script()
    lab_home = tmp_path / "labhome"
    (lab_home / "cache").mkdir(parents=True)
    monkeypatch.setattr(mod, "LAB_HOME", lab_home)
    monkeypatch.setattr(mod, "REPO_ROOT", tmp_path)
    (tmp_path / "reports" / "hunts").mkdir(parents=True)
    return mod, lab_home, tmp_path


def _rows(path: Path, rows: list[dict]) -> Path:
    path.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    return path


SECTOR_WINDOW = ["101", "202", "303", "404", "505", "606"]


@pytest.fixture
def fixed_sky(monkeypatch):
    """A sector window that never changes and no calibration anchors, so the
    slice is exactly 'the window minus what is done' and nothing else."""
    monkeypatch.setattr(a04, "sector_targets",
                        lambda sector, max_pages=8, **_: list(SECTOR_WINDOW))
    monkeypatch.setattr(a04, "RECOVERY_TARGETS", ())


# ── (b) targets ──────────────────────────────────────────────────────────────

def test_a_finished_target_is_never_picked_again(hunt, fixed_sky):
    """Seed finished work in every place the lane records it — an open checkpoint,
    a committed receipt — and the next pick must be only what is left.

    Seen red: drop ``t not in already`` from ``a05.hunt_slice``'s pool filter and
    the slice comes back with 101/202 in it."""
    mod, lab_home, repo = hunt
    _rows(lab_home / "a05-hunt-2026-09-09-s30.jsonl",
          [{"tic": "101", "outcome": "searched"},
           {"tic": "303", "outcome": "skipped-no-product"}])
    (repo / "reports/hunts/hunt-2026-09-08-s30.json").write_text(json.dumps(
        {"targets": [{"tic": "202", "outcome": "searched"}]}), encoding="utf-8")

    _n, picked = a05.hunt_slice(30, 10, mod.prior_targets())

    assert picked, "the lane found nothing to do while sky was left"
    assert not {"101", "202", "303"} & set(picked), (
        f"the lane re-picked finished targets: {picked}")
    assert set(picked) == {"404", "505", "606"}


def test_a_quarantined_receipt_leaves_no_hole(hunt, fixed_sky):
    """The fear in the wrapper's own comment: an ungraded receipt is moved out of
    reports/hunts/, so the receipt glob no longer sees its targets. They stay done
    because the CHECKPOINT that produced them stays in LAB_HOME, and
    ``prior_targets`` reads checkpoints too.

    Seen red: restrict ``prior_targets`` to the reports/hunts receipt glob (delete
    the checkpoint loop) and 101/202 reappear in the next slice."""
    mod, lab_home, repo = hunt
    hid = "hunt-2026-09-07-s30"
    _rows(lab_home / f"a05-{hid}.jsonl",
          [{"tic": "101", "outcome": "searched"},
           {"tic": "202", "outcome": "searched"}])
    receipt = repo / "reports/hunts" / f"{hid}.json"
    receipt.write_text(json.dumps({"targets": [
        {"tic": "101", "outcome": "searched"},
        {"tic": "202", "outcome": "searched"}]}), encoding="utf-8")

    settled = mod.settle_receipt(receipt, None)          # check_a05 -> None
    assert not receipt.exists() and settled.parent == lab_home / "ungraded"

    _n, picked = a05.hunt_slice(30, 10, mod.prior_targets())
    assert not {"101", "202"} & set(picked), (
        f"quarantine punched a hole and the lane re-searched: {picked}")


def test_a_crash_resumes_without_redoing_finished_targets():
    """A crash mid-slice leaves a checkpoint and no receipt. Resuming it is
    allowed; re-searching the targets it already finished is not.

    What counts as the unit is the SEARCH: the rows ``run_a05`` emits through
    ``on_row`` (one per newly completed target, the checkpoint's append hook).
    The wrap's placebo control later re-READS a deterministic subset of the
    slice's searched curves (from cache) to run the epoch-scrambled null — that
    is the receipt's negative control, run once per receipt, not a re-search, and
    it is why this test does not simply assert on every loader call.

    Seen red: make ``run_a05``'s pending list ignore ``rows_by_tic`` (``pending =
    list(targets)``) and 101 is searched and checkpointed a second time."""
    loaded: list[str] = []
    emitted: list[str] = []

    def loader(tic):
        loaded.append(tic)
        return None                     # skipped-no-product: no network, no flux

    result = a05.run_a05(
        sector=30, targets=["101", "202", "303"],
        done_rows=[{"tic": "101", "outcome": "searched", "sde": 4.2}],
        curve_loader=loader, catalog=lambda *a, **k: None,
        on_row=lambda row: emitted.append(row["tic"]))

    assert emitted == ["202", "303"], f"a finished target was re-run: {emitted}"
    assert loaded[:2] == ["202", "303"], f"search stage loaded: {loaded}"
    assert result.complete
    assert [r["tic"] for r in result.rows] == ["101", "202", "303"], (
        "the finished row must be inherited into the receipt, not dropped")


# ── (b) slices ───────────────────────────────────────────────────────────────

def test_a_receipted_slice_is_never_resumed(hunt):
    """A checkpoint whose receipt is committed is finished. The lane must open a
    NEW slice, not resume — a resume would rebuild and republish the same receipt.

    Seen red: make ``is_retired`` return False and ``find_checkpoint`` hands the
    finished checkpoint straight back."""
    mod, lab_home, repo = hunt
    done = "hunt-2026-09-08-s30"
    _rows(lab_home / f"a05-{done}.jsonl", [{"tic": "101", "outcome": "searched"}])
    (repo / "reports/hunts" / f"{done}.json").write_text("{}", encoding="utf-8")

    hunt_id, ckpt = mod.find_checkpoint(30)
    assert hunt_id != done
    assert not ckpt.exists(), "the 'new' slice is an existing checkpoint"


def test_an_open_slice_is_resumed_not_restarted(hunt):
    """The other half: an OPEN checkpoint (crash, soft budget) is resumed, so its
    finished rows are inherited instead of a fresh slice starting beside it."""
    mod, lab_home, _repo = hunt
    open_id = "hunt-2026-09-09-s30"
    _rows(lab_home / f"a05-{open_id}.jsonl", [{"tic": "101", "outcome": "searched"}])
    hunt_id, _ckpt = mod.find_checkpoint(30)
    assert hunt_id == open_id


# ── (a) the lane picks its own sector ────────────────────────────────────────

@pytest.fixture
def slot(tmp_path):
    s = make_slot(tmp_path)
    (s.lab / "hunt.sector").write_text("30\n", encoding="utf-8")
    (s.lab / "hunt-sectors").write_text("3,30\n", encoding="utf-8")
    return s


def _sector(slot) -> str | None:
    argv = slot.runner_argv()
    return argv[argv.index("--sector") + 1] if "--sector" in argv else None


def test_the_preferred_sector_is_hunted_while_it_has_sky(slot):
    slot.run("hunt-2026-11-30-s30.json")
    assert _sector(slot) == "30"


def test_an_exhausted_sector_is_not_dispatched_again(slot):
    """THE LANE RULE. The runner records exhaustion in hunt-exhausted; the wrapper
    used to ignore it and pass ``--sector $(cat hunt.sector)`` every slot, so the
    same exhausted slice was resumed, regraded and re-recorded forever.

    Seen red: revert the wrapper's sector pick to ``sector=$(cat hunt.sector)``
    and the runner is dispatched on sector 30 again."""
    (slot.lab / "hunt-exhausted").write_text("30  # window consumed\n",
                                            encoding="utf-8")
    slot.run("hunt-2026-11-30-s3.json")
    assert _sector(slot) == "3", f"dispatched {slot.runner_argv()}"
    assert "sector 30 is exhausted" in slot.log_text()


def test_a_consumed_lane_stands_down_and_says_so(slot):
    """Every assigned sector used up: hunt nothing, exit 0, leave a sentence."""
    (slot.lab / "hunt-exhausted").write_text("3\n30\n", encoding="utf-8")
    proc = slot.run("hunt-2026-11-30-s30.json")
    assert proc.returncode == 0
    assert not slot.hunt_ran()
    assert "lane consumed" in slot.log_text()


# ── (c) the lane shares the box ──────────────────────────────────────────────

def _lease_stub(tmp_path: Path, text: str, rc: int = 0) -> Path:
    stub = tmp_path / "gpu_lease_stub.py"
    stub.write_text(f"import sys\nprint({text!r})\nsys.exit({rc})\n",
                    encoding="utf-8")
    return stub


def _lease_env(stub: Path) -> dict:
    import sys
    return {"LAB_HUNT_GPU_LEASE": str(stub), "LAB_HUNT_LEASE_PY": sys.executable}


#
# THE LEASE RULE was retired 2026-12-01: the hunt is a CPU lane and no longer
# yields to personal-infra's GPU lease (it cost the 03:02 slot every night while
# the GPU campaign and deep lanes never consulted the lease — facts.json problem
# 7). These pin the retirement, so the installed drop-in that still sets
# LAB_HUNT_GPU_LEASE cannot bring the yield back.

def test_a_held_gpu_lease_no_longer_makes_the_cpu_hunt_yield(slot, tmp_path):
    """Seen red against the pre-2026-12-01 wrapper: the held lease YIELDED the
    slot and the runner was never dispatched."""
    stub = _lease_stub(tmp_path, '{"owner": "flywheel:ember-climb", "pid": 1}'
                                 '\nVRAM unknown (nvidia-smi not answering)')
    proc = slot.run("hunt-2026-11-30-s30.json", extra_env=_lease_env(stub))
    assert proc.returncode == 0, proc.stderr
    assert slot.hunt_ran(), "the CPU hunt yielded to a GPU lease"
    assert "YIELDED" not in slot.log_text()
    assert "LAB_HUNT_GPU_LEASE is set but ignored" in slot.log_text()


@pytest.mark.parametrize("text", [
    "free (no lease)\nVRAM unknown (nvidia-smi not answering)",
    '{"owner": "flywheel:ember-climb", "pid": 99999}\nSTALE: pid 99999 is dead\nx',
])
def test_a_free_or_stale_lease_lets_the_slot_run(slot, tmp_path, text):
    proc = slot.run("hunt-2026-11-30-s30.json",
                    extra_env=_lease_env(_lease_stub(tmp_path, text)))
    assert proc.returncode == 0, proc.stderr
    assert slot.hunt_ran()


def test_a_leftover_lease_path_cannot_block_the_hunt(slot, tmp_path):
    """The lease is no longer consulted, so a dangling path in a leftover drop-in
    is not a reason to skip the slot. Seen red against the pre-2026-12-01 wrapper
    ('cannot read the GPU lease', non-zero exit, nothing hunted)."""
    env = {"LAB_HUNT_GPU_LEASE": str(tmp_path / "moved-away" / "gpu_lease.py")}
    proc = slot.run("hunt-2026-11-30-s30.json", extra_env=env)
    assert proc.returncode == 0, proc.stderr
    assert slot.hunt_ran()
