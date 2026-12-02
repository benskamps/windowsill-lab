"""Receipts carry the bytes they pin — the guard and the carry (lab/evidence.py).

2026-12-01, campaign pass 343: A07 ran on the Linux box, whose cached Horizons
tables differ from the committed ``evidence/a07/`` copies by one fetch-date
header line. The receipt pinned the box's SHA-256; CI has no box cache, so
``check_a07`` found only the committed copy, the pin mismatched, and ``lab
verify`` graded A07 ``fail`` on main for a day. #207 fixed it by hand.

Two halves:

* **the guard** — every committed report whose checker resolves inputs through
  ``checks._evidence_path`` has a byte-matching copy of each pinned input under
  ``evidence/``. Stdlib only, so it runs in CI's lean pipeline job and fails the
  commit that introduces the gap, whoever made it. Strict on purpose: A07's
  "cache missing" is a documented ``None`` and A02's is ``needs-evidence``, but
  both milestones are promoted, and evidence/README.md's rule is that a promoted
  milestone's checker must be able to re-derive its number off-box. No pin is
  weakened and no receipt is exempted.
* **the carry** — ``lab carry-evidence --stage``, which the campaign and the
  generated nightly run after ``verify`` and before staging, so a robot commit
  brings those bytes with it.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from lab import evidence
from lab.publish import REPO_ROOT

#: The four Loam Horizons copies #207 committed beside win's.
PR207 = [
    "evidence/a07/8f0d6fc9a4fd/horizons-501-2026-01-01-2026-05-01-1h.txt",
    "evidence/a07/6de33fb467c2/horizons-502-2026-01-01-2026-05-01-1h.txt",
    "evidence/a07/b8a56b7e6a19/horizons-503-2026-01-01-2026-05-01-1h.txt",
    "evidence/a07/55a417e9a67c/horizons-504-2026-01-01-2026-05-01-1h.txt",
]


# --- the guard ---------------------------------------------------------------

def test_every_committed_pin_has_byte_matching_evidence():
    """THE guard. A gap here is a receipt CI cannot re-derive from the repo."""
    gaps = evidence.uncovered_pins(REPO_ROOT)
    assert not gaps, ("committed receipts pin bytes that are not in evidence/ "
                      "— run `lab carry-evidence <receipt>` on the box that ran "
                      "them and commit what it copies:\n  " + "\n  ".join(gaps))


def test_the_guard_actually_sees_the_pins():
    """Positive control: a guard that finds no pins passes vacuously. Main has
    six A02 and six A07 receipts; every one must contribute pins."""
    kinds: dict[str, int] = {}
    for path in evidence.committed_reports(REPO_ROOT):
        pins = evidence.pinned_inputs(json.loads(path.read_text(encoding="utf-8")))
        for pin in pins:
            kinds[pin.milestone] = kinds.get(pin.milestone, 0) + 1
    assert kinds.get("a07", 0) >= 6 * 4
    assert kinds.get("a02", 0) >= 6 * 2


def _mirror(tmp_path: Path, skip: str | None = None) -> Path:
    """A repo-shaped root of symlinks to the real reports + evidence, minus one."""
    root = tmp_path / "repo"
    (root / "reports").mkdir(parents=True)
    os.symlink(REPO_ROOT / "reports" / "receipts", root / "reports" / "receipts")
    for src in (REPO_ROOT / "evidence").rglob("*"):
        rel = src.relative_to(REPO_ROOT).as_posix()
        if src.is_file() and rel != skip:
            dest = root / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            os.symlink(src, dest)
    return root


@pytest.mark.skipif(os.name == "nt", reason="symlinks need privilege on Windows")
def test_negative_control_removing_a_pr207_file_reopens_the_gap(tmp_path):
    """Remove Loam's Callisto copy and the guard must name exactly the receipts
    that pin it — the 2026-12-01 receipt and the earlier Linux-box runs."""
    assert evidence.uncovered_pins(_mirror(tmp_path / "whole")) == []
    gaps = evidence.uncovered_pins(_mirror(tmp_path / "cut", skip=PR207[3]))
    assert gaps, "the guard did not notice a missing #207 evidence file"
    assert any(g.startswith("run-2026-12-01-0300-a07.json:") for g in gaps)
    assert all("horizons-504" in g and "55a417e9a67c" in g for g in gaps), gaps


def test_a_same_named_copy_with_other_bytes_does_not_count(tmp_path):
    """The 12/01 shape exactly: evidence/a07/<name> exists, its bytes differ."""
    root = tmp_path / "repo"
    (root / "evidence" / "a07").mkdir(parents=True)
    (root / "evidence" / "a07" / "h.txt").write_text("win's fetch\n")
    want = hashlib.sha256(b"loam's fetch\n").hexdigest()
    assert evidence.committed_match("h.txt", want, root) is None
    keyed = root / "evidence" / "a07" / want[:12] / "h.txt"
    keyed.parent.mkdir()
    keyed.write_bytes(b"loam's fetch\n")
    assert evidence.committed_match("h.txt", want, root) == keyed


def test_cache_dirs_mirror_the_checkers_own():
    """evidence.py restates the cache dirs to stay numpy-free; pin them."""
    pytest.importorskip("numpy")
    from lab import a01, a02, a07
    assert evidence.A01_CACHE == a01.CACHE_DIR
    assert evidence.A02_CACHE == a02.CACHE_DIR
    assert evidence.A07_CACHE == a07.CACHE_DIR


def test_pinned_inputs_match_what_the_checkers_really_look_up(monkeypatch):
    """Anti-drift: replay the REAL checkers over every committed A02/A07 receipt
    with no box cache (CI's view), recording each ``_evidence_path`` lookup. The
    set must equal ``pinned_inputs`` — a new lookup in checks.py that this module
    does not know about fails here — and no receipt may grade False."""
    pytest.importorskip("numpy")
    from lab import checks

    real = checks._evidence_path
    seen: set = set()

    def ci_view(name, *cache_dirs, sha256=None):
        seen.add((name, sha256))
        return real(name, sha256=sha256)        # no box cache, like CI

    monkeypatch.setattr(checks, "_evidence_path", ci_view)
    graded = 0
    for path in evidence.committed_reports(REPO_ROOT):
        report = json.loads(path.read_text(encoding="utf-8"))
        pins = evidence.pinned_inputs(report)
        if not pins:
            continue
        fn = {"a02": checks.check_a02, "a07": checks.check_a07}[pins[0].milestone]
        seen.clear()
        ok, detail = fn(report)
        assert ok is not False, f"{path.name} grades FAIL off-box: {detail}"
        assert seen == {(p.name, p.sha256) for p in pins}, path.name
        graded += 1
    assert graded >= 12


# --- the carry -----------------------------------------------------------------

def _git(repo: Path, *args: str) -> str:
    proc = subprocess.run(["git", *args], cwd=str(repo), capture_output=True,
                          text=True, check=True)
    return proc.stdout


@pytest.fixture
def box(tmp_path, monkeypatch):
    """A throwaway repo + box cache with the 12/01 shape: win's bytes committed at
    evidence/a07/<name>, Loam's (one header line different) in the box cache."""
    if shutil.which("git") is None:
        pytest.skip("needs git")
    repo = tmp_path / "repo"
    (repo / "reports" / "receipts").mkdir(parents=True)
    (repo / "evidence" / "a07").mkdir(parents=True)
    _git(repo, "init", "-q", "--initial-branch=main")
    _git(repo, "config", "user.email", "t@t")
    _git(repo, "config", "user.name", "t")
    cache = tmp_path / "cache" / "a07"
    cache.mkdir(parents=True)
    monkeypatch.setattr(evidence, "A07_CACHE", cache)
    names = {}
    for moon in ("Io", "Europa", "Ganymede", "Callisto"):
        name = f"horizons-{moon}.txt"
        (repo / "evidence" / "a07" / name).write_text(f"API_USER aug22\n{moon}\n")
        (cache / name).write_text(f"API_USER aug30\n{moon}\n")
        names[moon] = name
    (repo / "reports" / "receipts" / ".keep").write_text("")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "seed")

    def receipt(fname="run-2026-12-01-0300-a07.json", sha=None):
        cache_block = {
            moon: {"file": name,
                   "sha256": sha or hashlib.sha256((cache / name).read_bytes()).hexdigest()}
            for moon, name in names.items()}
        path = repo / "reports" / "receipts" / fname
        path.write_text(json.dumps({"experiment": evidence.A07_EXPERIMENT,
                                    "cache": cache_block}))
        return path

    return repo, cache, receipt


def test_carry_copies_the_box_bytes_to_the_sha_slot_and_stages_them(box, capsys):
    repo, cache, receipt = box
    receipt()
    assert evidence.uncovered_pins(repo), "fixture lost the 12/01 shape"
    assert evidence.main(["--stage"], root=repo) == 0
    out = capsys.readouterr().out
    assert out.count("carried A07") == 4 and out.count("staged evidence/a07/") == 4
    staged = _git(repo, "diff", "--cached", "--name-only").split()
    assert len(staged) == 4
    for rel in staged:
        dest = repo / rel
        sha = hashlib.sha256(dest.read_bytes()).hexdigest()
        assert rel == f"evidence/a07/{sha[:12]}/{dest.name}"
        assert dest.read_bytes() == (cache / dest.name).read_bytes()
    # win's committed copies were not touched
    assert _git(repo, "diff", "--cached", "--name-only", "--diff-filter=MD") == ""
    assert evidence.uncovered_pins(repo) == []


def test_carry_is_idempotent(box, capsys):
    repo, _cache, receipt = box
    receipt()
    assert evidence.main(["--stage"], root=repo) == 0
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "pass")
    receipt(fname="run-2026-12-02-0300-a07.json")     # a later run, same bytes
    capsys.readouterr()
    assert evidence.main(["--stage"], root=repo) == 0
    out = capsys.readouterr().out
    assert "4 pin(s) already in evidence/, 0 carried" in out
    assert _git(repo, "diff", "--cached", "--name-only") == ""


def test_untracked_debris_from_an_uncommitted_pass_is_staged_not_recopied(box):
    repo, _cache, receipt = box
    path = receipt()
    first = evidence.carry([path], root=repo)          # copied, never staged
    assert len(first.carried) == 4
    again = evidence.carry([path], root=repo)
    assert again.carried == [] and len(again.to_stage) == 4


def test_carry_refuses_bytes_that_do_not_match_the_pin(box, capsys):
    repo, _cache, receipt = box
    receipt(sha="ab" * 32)
    assert evidence.main(["--stage"], root=repo) == 1
    assert "REFUSED" in capsys.readouterr().out
    assert not any(p.is_dir() for p in (repo / "evidence" / "a07").iterdir())


def test_carry_plans_every_pin_before_copying_any(box):
    """One unsatisfiable pin and nothing at all is copied — no half-carried tree."""
    repo, cache, receipt = box
    path = receipt()
    (cache / "horizons-Callisto.txt").write_text("drifted after the run\n")
    res = evidence.carry([path], root=repo)
    assert not res.ok and len(res.refused) == 1 and res.carried == []
    assert not any(p.is_dir() for p in (repo / "evidence" / "a07").iterdir())


def test_carry_respects_the_size_cap(box):
    repo, _cache, receipt = box
    path = receipt()
    res = evidence.carry([path], root=repo, max_bytes=8)
    assert len(res.refused) == 4 and all("cap" in r for r in res.refused)
    assert not any(p.is_dir() for p in (repo / "evidence" / "a07").iterdir())


def test_the_size_cap_clears_every_committed_evidence_file():
    biggest = max(p.stat().st_size for p in (REPO_ROOT / "evidence").rglob("*")
                  if p.is_file())
    assert biggest < evidence.MAX_BYTES


def test_carry_never_overwrites_an_occupied_slot(box):
    repo, cache, receipt = box
    path = receipt()
    sha = hashlib.sha256((cache / "horizons-Io.txt").read_bytes()).hexdigest()
    squatter = repo / "evidence" / "a07" / sha[:12] / "horizons-Io.txt"
    squatter.parent.mkdir()
    squatter.write_text("someone else's bytes\n")
    res = evidence.carry([path], root=repo)
    assert any("refusing to overwrite" in r for r in res.refused)
    assert squatter.read_text() == "someone else's bytes\n"


def test_carry_refuses_a_pin_that_names_a_path(box):
    repo, _cache, _receipt = box
    path = repo / "reports" / "receipts" / "run-x-a07.json"
    path.write_text(json.dumps({"experiment": evidence.A07_EXPERIMENT,
                                "cache": {"Io": {"file": "../../etc/passwd",
                                                 "sha256": "ab" * 32}}}))
    res = evidence.carry([path], root=repo)
    assert res.refused and "no plain file" in res.refused[0]


def test_carry_only_reads_new_or_changed_reports(box):
    repo, _cache, receipt = box
    assert evidence.changed_reports(repo) == []
    path = receipt()
    assert evidence.changed_reports(repo) == [path]


def test_reports_without_pins_carry_nothing(box, capsys):
    repo, _cache, _receipt = box
    (repo / "reports" / "receipts" / "run-2026-12-01-0300-m01.json").write_text(
        json.dumps({"experiment": "m01", "status": "ok"}))
    assert evidence.main(["--stage"], root=repo) == 0
    assert "0 carried" in capsys.readouterr().out


# --- the generated nightly runners carry too ---------------------------------

def test_generated_runners_carry_after_verify_and_commit_evidence():
    from lab import setup
    sh = setup.nightly_script()
    assert (sh.index("-m lab.cli verify") < sh.index("-m lab.cli carry-evidence --stage")
            < sh.index("git add -A reports/"))
    assert "WITHHELD: 'lab carry-evidence' refused" in sh
    assert "-- pot.json physics-latest.json reports/ $evidence_path" in sh
    ps = setup.nightly_ps1()
    assert (ps.index("-m lab.cli verify") < ps.index("-m lab.cli carry-evidence --stage")
            < ps.index("git add -A reports/"))
    assert "-- $commitPaths" in ps
