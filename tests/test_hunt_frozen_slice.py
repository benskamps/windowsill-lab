"""A hunt slice is picked ONCE and resumed exactly — the frozen-slice rule.

The bug (windowsill-machine facts.json problem 1, 2026-12-01): every run of a
checkpoint re-enumerated the sector from MAST (page-capped) and re-picked the
top 200 by ``sha256(seed|tic)``. MAST's list moves between days, so the pick
moved, and ``run_a05`` keeps only rows whose TIC is in THIS run's pick: the s30
checkpoint banked 221 -> 585 rows while its in-slice count fell 182 -> 169, and
no receipt published after 2026-09-08.

Each test names the break it guards against; the PR body records each one RED
(against origin/main, and against a named mutation of this branch) before green.
"""
from __future__ import annotations

import hashlib
import importlib.util
import json
import random
from pathlib import Path

import pytest

from lab import a04, a05

ROOT = Path(__file__).resolve().parents[1]


def _load_script():
    spec = importlib.util.spec_from_file_location(
        "a05_hunt_frozen_slice", ROOT / "scripts" / "a05_hunt.py")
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
    # No calibration anchors: the slice is exactly the hunt territory.
    monkeypatch.setattr(a04, "RECOVERY_TARGETS", {})
    return mod, lab_home, tmp_path


def _rows(path: Path, rows: list[dict]) -> Path:
    path.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    return path


def _rank(tics, seed=a05.DEFAULT_SEED):
    """The hunt's consistent-hash order, spelled out independently of the code
    under test (``sha256(seed|tic)``, the rule since 2026-08)."""
    return sorted(tics, key=lambda t: hashlib.sha256(f"{seed}|{t}".encode()).digest())


#: Two MAST listings of the "same" sector on two different days. Day 2 lost the
#: five TICs that ranked highest on day 1 and gained twenty new ones — the shape
#: of a page-capped enumeration whose ordering moved under it.
DAY1 = [str(1000 + i) for i in range(40)]
DAY2 = [t for t in DAY1 if t not in _rank(DAY1)[:5]] + [str(2000 + i) for i in range(20)]


class _StubPool:
    def __init__(self, *_a, **_kw):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        return False

    def map(self, fn, items):
        return list(map(fn, items))


# ── 1. freezing survives a changed MAST enumeration ──────────────────────────

def test_the_slice_survives_a_changed_mast_enumeration(hunt, monkeypatch):
    """Two production runs of ONE checkpoint, MAST answering differently each
    time. The second run must search the first run's slice and nothing else, and
    must close it with every banked row counted.

    Seen red on origin/main: run 2 re-picks the top 10 of DAY2, so it searches
    TICs run 1 never picked and drops run-1 rows that fell out of the new pick —
    exactly the 182 -> 169 shrink of the live s30 checkpoint."""
    mod, lab_home, _repo = hunt
    monkeypatch.setattr(mod, "Pool", _StubPool)
    real_run = mod.a05.run_a05
    runs: list = []

    class _Stop:                        # stop main() before the receipt wrap
        complete = False
        rows: list = []

    def run_a05(*args, **kwargs):
        kwargs["curve_loader"] = lambda tic: None       # offline: no product
        if not runs:
            kwargs["max_new_targets"] = 4               # run 1 = a killed slot
        res = real_run(*args, **kwargs)
        runs.append(res)
        return _Stop()

    monkeypatch.setattr(mod.a05, "run_a05", run_a05)
    argv = ["a05_hunt.py", "--sector", "30", "--n", "10", "--minutes", "60",
            "--workers", "1"]

    listing = {"tics": DAY1}
    monkeypatch.setattr(mod.a04, "sector_targets",
                        lambda sector, max_pages=8, **_: list(listing["tics"]))
    monkeypatch.setattr("sys.argv", argv)
    assert mod.main() == 0
    first = runs[0]
    assert not first.complete and len(first.rows) == 4

    listing["tics"] = DAY2              # MAST moved overnight
    assert mod.main() == 0
    second = runs[1]

    pick1 = sorted(_rank(DAY1)[:10])
    assert sorted(r["tic"] for r in second.rows) == pick1, (
        "the second run searched a different slice than the first one froze")
    assert second.complete, "the resumed slice did not close"
    assert {r["tic"] for r in first.rows} <= {r["tic"] for r in second.rows}, (
        "rows banked by run 1 fell out of the slice")


def test_a_frozen_slice_never_enumerates_again(hunt):
    """Once the sidecar exists, MAST is not consulted for the slice at all."""
    mod, lab_home, _repo = hunt
    ckpt = lab_home / "a05-hunt-2026-12-01-s30.jsonl"
    rec, created = mod.resolve_slice(ckpt, 30, 10, [],
                                     enumerate_tics=lambda s: list(DAY1))
    assert created and a05.slice_sidecar(ckpt).exists()

    def boom(_s):
        raise AssertionError("re-enumerated a frozen slice")

    again, created2 = mod.resolve_slice(ckpt, 30, 10, [], enumerate_tics=boom)
    assert not created2
    assert again["targets"] == rec["targets"] == sorted(_rank(DAY1)[:10])
    assert again["n_enumerated"] == len(DAY1) and again["seed"] == a05.DEFAULT_SEED


def test_an_unreadable_sidecar_refuses_rather_than_repicking(hunt):
    """A guard that cannot see must refuse: re-freezing over a damaged sidecar
    would silently move the slice — the bug itself."""
    mod, lab_home, _repo = hunt
    ckpt = lab_home / "a05-hunt-2026-12-01-s30.jsonl"
    a05.slice_sidecar(ckpt).write_text('{"schema": 99}', encoding="utf-8")
    with pytest.raises(a05.A05Error):
        mod.resolve_slice(ckpt, 30, 10, [], enumerate_tics=lambda s: list(DAY1))


# ── 2. completion closes the slice ───────────────────────────────────────────

def test_completion_closes_the_slice_without_waiting_on_mast(hunt):
    """A slice is DONE when every frozen TIC has a row: searched, no-product, or
    an error after MAX_ERROR_ATTEMPTS tries. Only the truly pending TIC loads.

    Seen red on origin/main: ``split_resumable`` retries every error row forever,
    so the thrice-failed TIC is loaded again (and would be every slot)."""
    mod, _lab_home, _repo = hunt
    # Three, spelled out: the bound is a contract, not whatever the constant says.
    rows = ([{"tic": "1", "outcome": "searched", "sde": 4.0},
             {"tic": "2", "outcome": "skipped-no-product"}]
            + [{"tic": "3", "outcome": "error:A01NetworkError"}] * 3)
    inherit, retry = mod.split_resumable(rows)
    assert retry == []
    loaded: list[str] = []

    def loader(tic):
        loaded.append(tic)
        return None

    result = a05.run_a05(sector=30, targets=["1", "2", "3", "4"],
                         done_rows=inherit, curve_loader=loader,
                         catalog=lambda *a, **k: None)
    assert loaded[:1] == ["4"] and "3" not in loaded, f"loaded {loaded}"
    assert result.complete
    assert {r["tic"]: r["outcome"] for r in result.rows}["3"].startswith("error:")


def test_an_error_below_the_bound_is_still_retried(hunt):
    """The bound is a ceiling, not a shortcut: one or two outages are retried
    (an outage is not a search).

    Seen red under mutation: MAX_ERROR_ATTEMPTS = 1 gives up after one outage."""
    mod, _lab_home, _repo = hunt
    rows = [{"tic": "3", "outcome": "error:A01NetworkError"}] * 2
    inherit, retry = mod.split_resumable(rows)
    assert inherit == [] and [r["tic"] for r in retry] == ["3"]
    # A real row after earlier errors settles the TIC outright.
    inherit, retry = mod.split_resumable(rows + [{"tic": "3", "outcome": "searched"}])
    assert retry == [] and [r["outcome"] for r in inherit] == ["searched"]


# ── 3. the migration rule ────────────────────────────────────────────────────

def test_a_pre_freeze_checkpoint_migrates_to_its_banked_tics(hunt):
    """>= n banked: the slice IS the banked set (minus recovery anchors and
    anything searched in ANOTHER checkpoint or receipt). Nothing is enumerated
    and no banked row is dropped — the live s30 case (584 banked, n=200)."""
    mod, lab_home, repo = hunt
    ckpt = lab_home / "a05-hunt-2026-09-09-s30.jsonl"
    banked = [str(5000 + i) for i in range(12)]
    rows = [{"tic": t, "outcome": "searched"} for t in banked]
    rows.append({"tic": "5003", "outcome": "error:A01NetworkError"})   # dup tic
    _rows(ckpt, rows)
    # 5011 was also searched by another slice: excluded so it is never counted twice.
    (repo / "reports/hunts/hunt-2026-09-08-s30.json").write_text(json.dumps(
        {"targets": [{"tic": "5011", "outcome": "searched"}]}), encoding="utf-8")

    def boom(_s):
        raise AssertionError("migration with enough banked rows enumerated MAST")

    rec, created = mod.resolve_slice(ckpt, 30, 10, rows, enumerate_tics=boom)
    assert created and rec["rule"] == "migrated"
    assert rec["targets"] == sorted(set(banked) - {"5011"})
    assert rec["n_enumerated"] is None and rec["topped_up"] == 0


def test_a_short_pre_freeze_checkpoint_is_topped_up_by_hash_rank(hunt):
    """< n banked: keep every banked TIC, add the next ones by the SAME hash rank
    from a fresh enumeration, excluding the banked set and prior searches."""
    mod, lab_home, _repo = hunt
    ckpt = lab_home / "a05-hunt-2026-09-09-s30.jsonl"
    # Banked = 3 TICs that are NOT the top of DAY2 (they came from DAY1's pick).
    banked = _rank(DAY1)[:3]
    other = lab_home / "a05-hunt-2026-09-01-s30.jsonl"
    prior = _rank(DAY2)[0]
    _rows(other, [{"tic": prior, "outcome": "searched"}])
    rows = [{"tic": t, "outcome": "skipped-no-product"} for t in banked]
    rec, _ = mod.resolve_slice(ckpt, 30, 10, rows, enumerate_tics=lambda s: list(DAY2))
    expected_extra = [t for t in _rank(DAY2) if t not in banked and t != prior][:7]
    assert rec["rule"] == "migrated+topup" and rec["topped_up"] == 7
    assert rec["targets"] == sorted(set(banked) | set(expected_extra))
    assert rec["n_enumerated"] == len(DAY2)


# ── 4. no result field influences selection ──────────────────────────────────

class _TicOnly(dict):
    """A checkpoint row that may be asked for its TIC and nothing else."""

    def __getitem__(self, key):
        if key != "tic":
            raise AssertionError(f"slice selection read result field {key!r}")
        return dict.__getitem__(self, key)

    def get(self, key, default=None):
        if key != "tic":
            raise AssertionError(f"slice selection read result field {key!r}")
        return dict.get(self, key, default)


@pytest.mark.parametrize("n", [5, 50])     # migrated, and migrated + top-up
def test_no_result_field_reaches_the_selection(hunt, n):
    """Tripwire rows (any non-TIC read raises) plus a shuffle of every result
    field across rows: the frozen list must not move.

    Seen red under mutation: let the migration keep only ``outcome ==
    "searched"`` rows (a 'clean up the failures' edit) and both halves fail."""
    mod, lab_home, _repo = hunt
    ckpt = lab_home / "a05-hunt-2026-09-09-s30.jsonl"
    tics = [str(7000 + i) for i in range(20)]
    outcomes = (["searched"] * 10 + ["skipped-no-product"] * 6
                + ["error:A01NetworkError"] * 4)
    rows = [{"tic": t, "outcome": o, "sde": float(i), "disposition": "x",
             "fap": {"fap_graded": i / 20}}
            for i, (t, o) in enumerate(zip(tics, outcomes))]
    enum = lambda s: list(DAY1)                                  # noqa: E731

    base, _ = mod.resolve_slice(ckpt, 30, n, [_TicOnly(r) for r in rows],
                                persist=False, enumerate_tics=enum)
    rng = random.Random(7)
    for _ in range(5):
        fields = [{k: v for k, v in r.items() if k != "tic"} for r in rows]
        rng.shuffle(fields)
        shuffled = [{"tic": r["tic"], **f} for r, f in zip(rows, fields)]
        again, _ = mod.resolve_slice(ckpt, 30, n, shuffled, persist=False,
                                     enumerate_tics=enum)
        assert again["targets"] == base["targets"]
    assert set(tics) <= set(base["targets"]), (
        "a banked row was dropped from the slice on account of its result")


def test_the_receipt_states_the_frozen_rule(hunt):
    """The receipt's slice_rule and n_enumerated come from the frozen record, so
    a migrated slice never claims to be one enumeration's top-n."""
    rec = a05.freeze_slice(sector=30, n=3, banked=["1", "2", "3", "4"],
                           enumerate_tics=None)
    result = a05.run_a05(sector=30, targets=rec["targets"],
                         n_enumerated=rec["n_enumerated"],
                         slice_rule=a05.frozen_slice_rule(rec),
                         curve_loader=lambda t: None, catalog=lambda *a, **k: None)
    assert result.n_enumerated is None
    assert "migrated" in result.slice_rule and "no result field" in result.slice_rule
