"""Carry a run's pinned input bytes into ``evidence/`` before a robot commits it.

The failure this exists for (2026-12-01, campaign pass 343): A07 ran on the
Linux box, whose ``~/.lab/cache/a07`` Horizons tables differ from the committed
``evidence/a07/`` copies by one fetch-date header line. The receipt pinned the
SHA-256 of the box's bytes, CI has no box cache, so ``check_a07`` found only the
committed copy, the pin mismatched, and ``lab verify`` graded A07 ``fail`` —
main was red for a day until #207 committed the box's bytes by hand at
``evidence/a07/<sha256[:12]>/<name>``.

A receipt that pins bytes CI does not have is a commit that turns main red, so
the robot commit carries those bytes with it. ``carry()`` reads every new or
changed receipt under ``reports/``, lists the inputs a checker will look up via
``checks._evidence_path`` (the A02 VSX record and TESS light curve per measured
star; the four A07 Horizons tables), and for each pin with no byte-matching copy
anywhere under ``evidence/`` copies the box's cached file to the side-by-side
slot ``evidence/<m>/<sha256[:12]>/<name>`` that ``_evidence_path`` already
reads. It never overwrites, never copies bytes that do not hash to the pin, and
refuses files over :data:`MAX_BYTES` — and it plans every pin before copying
any, so a refusal leaves the tree exactly as it found it.

A pin it cannot satisfy is a REFUSAL (exit 1), and the campaign withholds the
publish: a receipt whose bytes cannot travel with it is the commit this module
exists to stop. ``tests/test_evidence.py`` is the other half — it fails CI on
the commit that introduces such a receipt, whatever committed it.

Stdlib only: the pipeline CI job and the campaign's commit step run it without
numpy. The cache directories are restated here rather than imported from
``a01``/``a02``/``a07`` (which import numpy); ``tests/test_evidence.py`` pins
them to the modules' own constants.
"""
from __future__ import annotations

import hashlib
import os
import subprocess
from dataclasses import dataclass
from pathlib import Path

from .labhome import CACHE as LAB_CACHE
from .labhome import LAB_HOME
from .publish import REPO_ROOT

#: Per-file cap on what a robot may commit. The repo is on GitHub (which warns
#: at 50 MB and refuses at 100 MB); the largest committed evidence file is a
#: ~2.0 MB TESS light curve. 10 MiB is 5x that — room for a longer sector, not
#: for a mistake.
MAX_BYTES = 10 * 1024 * 1024

A02_EXPERIMENT = "A02-variable-star-recovery"
A07_EXPERIMENT = "A07-galilean-clockwork"

#: The box cache directories each checker passes to ``_evidence_path``.
#: Mirrors a01.CACHE_DIR, a02.CACHE_DIR and a07.CACHE_DIR.
A01_CACHE = LAB_CACHE / "a01"
A02_CACHE = LAB_HOME / "cache" / "a02"
A07_CACHE = LAB_CACHE / "a07"


@dataclass(frozen=True)
class Pin:
    """One input a checker will look up by ``name`` and verify by ``sha256``."""
    milestone: str            # evidence/<milestone>/ — where a carried copy goes
    name: str
    sha256: str
    cache_dirs: tuple         # the box cache dirs the checker searches first
    what: str                 # human label for messages


def pinned_inputs(report: dict) -> list[Pin]:
    """Every (name, sha256) a checker resolves through ``_evidence_path``.

    Kept in step with the three ``_evidence_path(`` call sites in checks.py
    (check_a02 x2, check_a07); ``tests/test_evidence.py`` replays the real
    checkers and fails if this list drifts from what they actually look up.
    Pins are reported as found — a blank name or sha comes back as-is so the
    caller can refuse it rather than this function hiding it.
    """
    if not isinstance(report, dict):
        return []
    pins: list[Pin] = []
    exp = report.get("experiment")
    if exp == A07_EXPERIMENT:
        cache = report.get("cache")
        if isinstance(cache, dict):
            for moon, pin in cache.items():
                pin = pin if isinstance(pin, dict) else {}
                pins.append(Pin("a07", str(pin.get("file", "")),
                                str(pin.get("sha256") or ""), (A07_CACHE,),
                                f"A07 {moon} Horizons table"))
    elif exp == A02_EXPERIMENT:
        for row in report.get("targets") or []:
            if not isinstance(row, dict) or row.get("outcome") != "measured":
                continue
            ident = row.get("ident")
            prov = ((row.get("vsx") or {}).get("provenance") or {})
            pins.append(Pin("a02", str(prov.get("cache_file", "")),
                            str(prov.get("sha256") or ""), (A02_CACHE,),
                            f"A02 {ident} VSX record"))
            phot = row.get("photometry") or {}
            pins.append(Pin("a02", str(phot.get("cache_file", "")),
                            str(phot.get("sha256") or ""), (A01_CACHE,),
                            f"A02 {ident} TESS light curve"))
    return pins


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _pin_problem(pin: Pin) -> str | None:
    """A pin no lookup can honour — refused rather than skipped."""
    if not pin.name or pin.name in (".", "..") or "/" in pin.name or "\\" in pin.name:
        return f"{pin.what}: pin names no plain file ({pin.name!r})"
    if len(pin.sha256) != 64 or any(c not in "0123456789abcdef" for c in pin.sha256):
        return f"{pin.what}: pin carries no SHA-256 ({pin.sha256!r})"
    return None


def committed_match(name: str, sha256: str, root: Path = REPO_ROOT) -> Path | None:
    """The copy under ``evidence/`` whose bytes match the pin, if any.

    Searches exactly where ``checks._evidence_path`` searches with no box cache
    (every ``evidence/<sub>/<name>`` and ``evidence/<sub>/<sha256[:12]>/<name>``),
    i.e. what CI and a fresh clone will find.
    """
    base = root / "evidence"
    if not base.is_dir():
        return None
    for sub in sorted(base.glob("*")):
        for candidate in (sub / name, sub / sha256[:12] / name):
            if candidate.is_file() and _sha256(candidate) == sha256:
                return candidate
    return None


def committed_reports(root: Path = REPO_ROOT) -> list[Path]:
    """Every report ``lab verify`` reads from the repo (not from ``LAB_HOME``)."""
    reports = root / "reports"
    paths = list(reports.glob("[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]*.json"))
    paths += (reports / "receipts").glob(
        "run-[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]-*.json")
    return sorted(paths)


def uncovered_pins(root: Path = REPO_ROOT) -> list[str]:
    """Pins in committed reports that ``evidence/`` alone cannot satisfy.

    The CI guard: on a fresh clone (no box cache) each of these either fails its
    pin against a same-named committed copy — main goes red, as A07 did on
    2026-12-01 — or cannot be re-derived at all. Empty means every pinned input
    a checker will look up is in the repo, byte for byte.
    """
    import json

    gaps: list[str] = []
    for rpath in committed_reports(root):
        try:
            report = json.loads(rpath.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue                    # verify names unreadable reports itself
        for pin in pinned_inputs(report):
            problem = _pin_problem(pin)
            if problem:
                gaps.append(f"{rpath.name}: {problem}")
            elif committed_match(pin.name, pin.sha256, root) is None:
                gaps.append(f"{rpath.name}: {pin.what} {pin.name} "
                            f"(sha256 {pin.sha256[:12]}) has no byte-matching "
                            f"copy under evidence/ — expected at "
                            f"evidence/{pin.milestone}/{pin.sha256[:12]}/{pin.name}")
    return gaps


def _git(root: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *args], cwd=str(root), capture_output=True,
                          text=True, check=False)


def changed_reports(root: Path = REPO_ROOT) -> list[Path]:
    """Report JSONs under ``reports/`` that are new or changed against HEAD.

    Exactly the set the campaign's ``git add -A -- reports/`` is about to stage.
    """
    proc = _git(root, "status", "--porcelain=v1", "-z", "--untracked-files=all",
                "--", "reports/")
    if proc.returncode != 0:
        raise RuntimeError(f"git status failed: {proc.stderr.strip()}")
    out: list[Path] = []
    entries = proc.stdout.split("\0")
    i = 0
    while i < len(entries):
        entry = entries[i]
        i += 1
        if len(entry) < 4:
            continue
        status, path = entry[:2], entry[3:]
        if status[0] in "RC":
            i += 1                      # a rename/copy carries its source next
        if "D" in status or not path.endswith(".json"):
            continue
        p = root / path
        if p.is_file():
            out.append(p)
    return sorted(out)


def _tracked(root: Path, path: Path) -> bool:
    rel = path.relative_to(root).as_posix()
    return _git(root, "ls-files", "--error-unmatch", "--", rel).returncode == 0


@dataclass
class CarryResult:
    carried: list            # [(Pin, dest Path)] newly copied
    present: list            # [(Pin, Path)] already byte-matched under evidence/
    to_stage: list           # [Path] evidence files the commit must include
    refused: list            # [str] reasons — any entry means nothing was copied

    @property
    def ok(self) -> bool:
        return not self.refused


def carry(reports: list[Path], *, root: Path = REPO_ROOT,
          max_bytes: int = MAX_BYTES, dry_run: bool = False) -> CarryResult:
    """Make every pin in ``reports`` resolvable from ``evidence/`` alone.

    Plans all pins first; if any is refused, copies nothing. Idempotent: a pin
    already byte-matched under ``evidence/`` is left alone (and, if that copy is
    untracked — debris of an earlier pass that never committed — it is returned
    in ``to_stage`` so it ships with this receipt).
    """
    import json

    result = CarryResult([], [], [], [])
    planned: dict[Path, tuple[Pin, Path]] = {}
    for rpath in reports:
        try:
            report = json.loads(Path(rpath).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue                    # unreadable reports are verify's to name
        for pin in pinned_inputs(report):
            problem = _pin_problem(pin)
            if problem:
                result.refused.append(f"{Path(rpath).name}: {problem}")
                continue
            have = committed_match(pin.name, pin.sha256, root)
            if have is not None:
                result.present.append((pin, have))
                if not _tracked(root, have) and have not in result.to_stage:
                    result.to_stage.append(have)
                continue
            dest = root / "evidence" / pin.milestone / pin.sha256[:12] / pin.name
            if dest in planned:
                continue                # two receipts pinning the same bytes
            source = None
            for d in pin.cache_dirs:
                cand = Path(d) / pin.name
                if cand.is_file() and _sha256(cand) == pin.sha256:
                    source = cand
                    break
            if source is None:
                result.refused.append(
                    f"{Path(rpath).name}: {pin.what} {pin.name} "
                    f"(sha256 {pin.sha256[:12]}) — no bytes on this box or under "
                    "evidence/ match the pin, so CI could not re-derive this receipt")
                continue
            size = source.stat().st_size
            if size > max_bytes:
                result.refused.append(
                    f"{Path(rpath).name}: {pin.what} {source} is {size:,} bytes, "
                    f"over the {max_bytes:,}-byte cap for committed evidence — "
                    "a human decides whether this belongs on GitHub")
                continue
            if dest.exists():
                # Same name, same 12-hex slot, different bytes: never overwrite.
                result.refused.append(
                    f"{Path(rpath).name}: {dest.relative_to(root)} exists with "
                    "bytes that do not match the pin — refusing to overwrite")
                continue
            planned[dest] = (pin, source)

    if result.refused or dry_run:
        if dry_run and not result.refused:
            result.carried = [(pin, dest) for dest, (pin, _src) in planned.items()]
        return result

    for dest, (pin, source) in planned.items():
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_name(f".{dest.name}.carry.tmp")
        data = source.read_bytes()
        if hashlib.sha256(data).hexdigest() != pin.sha256:
            # The cache changed under us between plan and copy.
            result.refused.append(f"{source} changed while being carried")
            continue
        with open(tmp, "xb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        try:
            os.link(tmp, dest)          # fails if dest appeared: never overwrite
        finally:
            tmp.unlink()
        result.carried.append((pin, dest))
        result.to_stage.append(dest)
    return result


def main(args: list[str], root: Path = REPO_ROOT) -> int:
    """``lab carry-evidence [--stage] [--dry-run] [report.json ...]``."""
    stage = "--stage" in args
    dry = "--dry-run" in args
    paths = [Path(a) for a in args if not a.startswith("-")]
    try:
        reports = paths or changed_reports(root)
    except RuntimeError as exc:
        print(f"carry-evidence: {exc}")
        return 1
    res = carry(reports, root=root, dry_run=dry)
    for pin, dest in res.carried:
        verb = "would carry" if dry else "carried"
        print(f"  {verb} {pin.what}: {dest.relative_to(root)}")
    if res.refused:
        for reason in res.refused:
            print(f"  REFUSED {reason}")
        print(f"carry-evidence: {len(res.refused)} pin(s) cannot travel with "
              "their receipt — nothing copied; do not publish this commit")
        return 1
    if stage and res.to_stage and not dry:
        rels = [p.relative_to(root).as_posix() for p in res.to_stage]
        proc = _git(root, "add", "--", *rels)
        if proc.returncode != 0:
            print(f"carry-evidence: git add failed: {proc.stderr.strip()}")
            return 1
        for rel in rels:
            print(f"  staged {rel}")
    print(f"carry-evidence: {len(reports)} report(s), {len(res.present)} pin(s) "
          f"already in evidence/, {len(res.carried)} "
          f"{'to carry' if dry else 'carried'}")
    return 0
