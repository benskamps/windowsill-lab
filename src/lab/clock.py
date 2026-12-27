"""The lab clock: one timer, one lock, one ledger (docs/design/lab-clock.md).

    python -m lab.clock tick           one tick: gates, GPU phase, CPU phase, ONE commit
    python -m lab.clock tick --plan    every gate and job decision; runs and writes nothing

``windowsill-clock.timer`` fires ``windowsill-clock.service`` (oneshot) at 03, 09, 15
and 21:00 local, which runs ``scripts/lab-clock.sh`` → this module. It replaces three
drivers that shared one clone with no shared lock: the campaign's long-running bash
loop, the hunt timer and the selftest at the tail of the 21:00 pass.

THE TICK, in order:

0. Gates, each recorded on refusal: ``flock ~/.lab/clock.lock`` (no wait) →
   ``game-yield status`` → GitHub reachable (retried for 2 min) → a clean clone on
   main, then campaign.sh's own ``safe_pull_rebase`` (called, not copied).
1. GPU phase: ONE ``gpu_lease.hold(owner="windowsill-clock", wait_s=0)`` around all GPU
   work. Busy defers the whole phase — never a partial run. Inside: ``lab next``
   (planner v5 + the rest rule) then ``lab verify``, then the daily selftest when due.
2. CPU phase, no lease: the A05 hunt through ``scripts/a05-hunt-slot.sh`` in clock mode,
   its ``--minutes`` clipped so the tick ends ≥10 min before the next tick AND before
   Ember's hours (camgate's ``in_ember_hours``, imported, never copied).
3. Publish once: the tick's receipts in ONE commit, ``clock: tick <n> <date> <jobs>``,
   pushed with campaign.sh's ``push_retry``. The publish gates are the lanes' own —
   ``lab verify`` withholds the campaign; rc + receipt + ``check_a05: True`` gate the
   hunt (inside the slot); selftest is never a gate. The clock only sequences them.
4. One line in ``~/.lab/clock.jsonl``. DONE MEANS A RECEIPT: a job that ran and left
   none is ``ran-no-receipt``, never success.

No boot pass, no catch-up: a missed tick is simply missed.
"""
from __future__ import annotations

import argparse
import fcntl
import importlib.util
import json
import os
import re
import subprocess
import sys
import time
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Callable

#: Local hours the timer fires (windowsill-clock.timer must say the same).
HOURS = (3, 9, 15, 21)
#: The selftest's turn: the first tick at or after this local hour, once per local day.
SELFTEST_HOUR = 21
#: Network gate: retry this long, this often.
NET_RETRY_S = 120
NET_RETRY_EVERY_S = 10
#: The tick ends at least this long before the next tick and before Ember's hours.
MARGIN_MIN = 10
#: What the hunt spends AFTER its soft wall: the sky lookups' own grace
#: (a05_hunt.SKY_LOOKUP_GRACE_SECONDS = 300) plus receipt, grade and pot refresh.
HUNT_WRAP_MIN = 10
#: The hunt's own ceiling (a05-hunt-slot.sh's historical --minutes).
HUNT_MAX_MIN = 100
#: Below this a slice cannot make progress worth a startup; skip the hunt instead.
HUNT_MIN_MIN = 15
#: The lease's expiry, i.e. how long a dead holder can wedge it.
GPU_LEASE_MIN = 120
LEASE_OWNER = "windowsill-clock"
#: Seeds continue campaign.sh's numbering (SEED_BASE + pass), so no seed is reused.
SEED_BASE = int(os.environ.get("LAB_CAMPAIGN_SEED", "1000"))
DEVICE = os.environ.get("LAB_CAMPAIGN_DEVICE", "cuda")

DECISIONS = ("ran", "rest", "deferred", "skipped", "failed", "ran-no-receipt")
#: --plan only: a probe that could not see reports `unknown`, never a plan.
PLAN_DECISIONS = DECISIONS + ("unknown",)
JOBS = ("campaign", "selftest", "hunt")
#: Paths the campaign owns (campaign.sh stages exactly these).
CAMPAIGN_PATHS = ("pot.json", "physics-latest.json", "reports/")
#: The committed proof that the clock is alive and its planner works, whether the
#: campaign ran or rested. Consumer: ``lab.freshness`` (freshness.yml's alarm).
CLOCK_STAMP = "reports/clock.json"


# ── dependencies (every one injectable) ────────────────────────────────────

class Done:
    def __init__(self, returncode: int, stdout: str = ""):
        self.returncode, self.stdout = returncode, stdout


def _run(argv, env=None, cwd=None, timeout=None) -> Done:
    """The real runner: stdout+stderr captured together, never raises on rc."""
    try:
        p = subprocess.run([str(a) for a in argv], cwd=cwd, timeout=timeout, text=True,
                           env={**os.environ, **(env or {})},
                           stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        return Done(p.returncode, p.stdout or "")
    except subprocess.TimeoutExpired as e:
        out = e.stdout.decode() if isinstance(e.stdout, bytes) else (e.stdout or "")
        return Done(124, out + f"\n(timed out after {timeout}s)")
    except OSError as e:
        return Done(127, f"{type(e).__name__}: {e}")


def _load(env_var: str, name: str):
    """Import a personal-infra module from the path in ``env_var`` (the way the hunt's
    lease drop-in located gpu_lease.py). Returns (module | None, why-not)."""
    path = os.environ.get(env_var, "")
    if not path:
        return None, f"{env_var} is not set"
    try:
        spec = importlib.util.spec_from_file_location(name, path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod, ""
    except Exception as e:  # noqa: BLE001 — a guard that cannot see must refuse
        return None, f"cannot import {path}: {type(e).__name__}: {e}"


@dataclass
class Deps:
    repo: Path
    lab: Path
    py: str
    now: Callable[[], datetime]          # naive LOCAL time, like camgate's
    run: Callable[..., Any] = _run
    lease: Any = None                    # gpu_lease module (Busy, hold, read, stale_reason)
    camgate: Any = None                  # camgate module (in_ember_hours, EMBER_HOURS)
    sleep: Callable[[float], None] = time.sleep
    hunt_max_minutes: int = HUNT_MAX_MIN
    lease_why: str = "no GPU lease configured"
    camgate_why: str = "camgate not configured"
    game_yield: str = "game-yield"


def default_deps(repo: Path | None = None, lab: Path | None = None) -> Deps:
    repo = Path(repo or os.environ.get("LAB_CLOCK_REPO")
                or Path(__file__).resolve().parents[2])
    lab = Path(lab or os.environ.get("LAB_CLOCK_LAB") or Path.home() / ".lab")
    lease, lease_why = _load("LAB_CLOCK_GPU_LEASE", "gpu_lease")
    cam, cam_why = _load("LAB_CLOCK_CAMGATE", "camgate")
    return Deps(repo=repo, lab=lab,
                py=os.environ.get("LAB_CLOCK_PY") or str(repo / ".venv/bin/python3"),
                now=datetime.now, lease=lease, camgate=cam,
                lease_why=lease_why, camgate_why=cam_why,
                hunt_max_minutes=int(os.environ.get("LAB_CLOCK_HUNT_MAX_MIN", HUNT_MAX_MIN)),
                game_yield=os.environ.get("LAB_CLOCK_GAME_YIELD", "game-yield"))


# ── small helpers ───────────────────────────────────────────────────────────

def _iso(t: datetime) -> str:
    return t.astimezone().isoformat(timespec="seconds")


def _job(name, decision, reason, rc=None, receipt=None, seconds=0.0) -> dict:
    return {"job": name, "decision": decision, "reason": reason, "rc": rc,
            "receipt": receipt, "seconds": round(seconds, 1)}


def _rel(repo: Path, path: str) -> str:
    p = Path(path)
    try:
        return str(p.resolve().relative_to(repo.resolve())) if p.is_absolute() else str(p)
    except ValueError:
        return str(p)


def _receipts(repo: Path, pattern: str) -> set[str]:
    d = repo / "reports" / "receipts"
    return {str(p.relative_to(repo)) for p in d.glob(pattern)} if d.is_dir() else set()


def _campaign_lib(deps: Deps, fn: str) -> list[str]:
    """Run one of campaign.sh's functions in its documented library mode."""
    return ["bash", "-c", f'LAB_CAMPAIGN_LIB=1 . "$1" && {fn}', "lab-clock",
            str(deps.repo / "scripts" / "campaign.sh")]


def _lib_env(deps: Deps) -> dict:
    return {"LAB_CAMPAIGN_REPO": str(deps.repo), "LAB_CAMPAIGN_PY": deps.py,
            "LAB_CAMPAIGN_LOG": str(deps.lab / "clock.log"),
            "LAB_CAMPAIGN_STATE": str(deps.lab / "campaign.iter")}


def _py_env(deps: Deps, **extra) -> dict:
    return {"PYTHONPATH": str(deps.repo / "src"), **extra}


def next_tick(now: datetime) -> datetime:
    for day in (0, 1):
        for h in HOURS:
            t = datetime.combine(now.date() + timedelta(days=day), datetime.min.time()) \
                + timedelta(hours=h)
            if t > now:
                return t
    raise AssertionError("unreachable")


def ledger_lines(lab: Path) -> list[dict]:
    try:
        text = (lab / "clock.jsonl").read_text(encoding="utf-8")
    except OSError:
        return []
    out = []
    for line in text.splitlines():
        try:
            out.append(json.loads(line))
        except ValueError:
            continue
    return out


def tick_number(deps: Deps) -> int:
    """max(campaign pass, clock tick) + 1, from the ledger, the git log and the state file."""
    best = 0
    for rec in ledger_lines(deps.lab):
        if isinstance(rec.get("tick"), int):
            best = max(best, rec["tick"])
    log = deps.run(["git", "log", "--format=%s", "-n", "4000"], cwd=deps.repo)
    for m in re.finditer(r"^(?:campaign: pass|clock: tick) (\d+) ", log.stdout or "", re.M):
        best = max(best, int(m.group(1)))
    try:
        best = max(best, int((deps.lab / "campaign.iter").read_text().strip() or 0))
    except (OSError, ValueError):
        pass
    return best + 1


# ── the lock ────────────────────────────────────────────────────────────────

@contextmanager
def _flock(path: Path):
    """Yields True when held, False when a previous tick holds it."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fh = open(path, "a")
    try:
        try:
            fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            yield False
            return
        yield True
    finally:
        fh.close()


def _lock_is_held(path: Path) -> bool:
    """Read-only probe: never creates the file."""
    try:
        fh = open(path, "r")
    except OSError:
        return False
    try:
        fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        fcntl.flock(fh, fcntl.LOCK_UN)
        return False
    except OSError:
        return True
    finally:
        fh.close()


# ── gates ───────────────────────────────────────────────────────────────────

def gate_interpreter(deps: Deps) -> tuple[bool, str]:
    """The unit runs the repo's .venv/bin/python3 (scripts/lab-clock.sh). Missing means
    every lab.cli call would die with rc=127 — refuse with that said, up front."""
    py = Path(deps.py)
    if py.is_file() and os.access(py, os.X_OK):
        return True, str(py)
    return False, (f"interpreter {py} is missing or not executable "
                   "(create the repo's .venv, or set LAB_CLOCK_PY)")


def _last_line(text: str) -> str:
    lines = [x.strip() for x in (text or "").splitlines() if x.strip()]
    return lines[-1][:200] if lines else "(no output)"


def gate_game(deps: Deps) -> tuple[bool, str]:
    r = deps.run([deps.game_yield, "status"])
    first = (r.stdout or "").strip().splitlines()[:1]
    if r.returncode != 0 or not first:
        return False, f"game-yield status unreadable (rc={r.returncode})"
    if first[0].startswith("YIELDING"):
        return False, first[0]
    return True, first[0]


def _online(deps: Deps) -> bool:
    r = deps.run(["git", "ls-remote", "--exit-code", "origin", "HEAD"],
                 cwd=deps.repo, timeout=30)
    return r.returncode == 0


def gate_network(deps: Deps) -> tuple[bool, str]:
    tries = NET_RETRY_S // NET_RETRY_EVERY_S + 1
    for i in range(tries):
        if _online(deps):
            return True, f"origin reachable (try {i + 1})"
        if i + 1 < tries:
            deps.sleep(NET_RETRY_EVERY_S)
    return False, f"origin unreachable after {tries} tries over {NET_RETRY_S}s"


def clone_state(deps: Deps) -> tuple[bool, str]:
    """campaign.sh's three pre-pull refusals, read-only."""
    br = (deps.run(["git", "rev-parse", "--abbrev-ref", "HEAD"], cwd=deps.repo).stdout
          or "").strip()
    if br != "main":
        return False, f"on '{br}' not main"
    if deps.run(["git", "diff", "--cached", "--quiet", "--"], cwd=deps.repo).returncode:
        return False, "pre-existing staged changes"
    if deps.run(["git", "diff", "--quiet", "--"], cwd=deps.repo).returncode:
        return False, "pre-existing tracked worktree changes"
    return True, "on main, clean"


def gate_sync(deps: Deps) -> tuple[bool, str]:
    ok, why = clone_state(deps)
    if not ok:
        return False, why
    r = deps.run(_campaign_lib(deps, "safe_pull_rebase"), env=_lib_env(deps), cwd=deps.repo)
    if r.returncode != 0:
        return False, "safe_pull_rebase failed (see ~/.lab/clock.log)"
    return True, "synced with origin/main"


# ── jobs ────────────────────────────────────────────────────────────────────

def selftest_due(deps: Deps, now: datetime) -> tuple[bool, str]:
    if now.hour < SELFTEST_HOUR:
        return False, f"not due: before {SELFTEST_HOUR:02d}:00 local"
    today = now.date().isoformat()
    for rec in ledger_lines(deps.lab):
        if str(rec.get("started", ""))[:10] != today:
            continue
        for j in rec.get("jobs", []):
            if j.get("job") == "selftest" and j.get("decision") in ("ran", "ran-no-receipt", "failed"):
                return False, f"not due: already ran today ({today}, tick {rec.get('tick')})"
    return True, f"due: first tick at or after {SELFTEST_HOUR:02d}:00 local on {today}"


def _withhold(deps: Deps) -> None:
    deps.run(_campaign_lib(deps, "withhold_pass"), env=_lib_env(deps), cwd=deps.repo)


def run_campaign(deps: Deps, seed: int) -> tuple[dict, bool]:
    """(job, publishable). Mirrors campaign.sh's pass body: next → verify → withhold."""
    t0 = time.monotonic()
    idle = deps.lab / "clock-next.idle"
    idle.unlink(missing_ok=True)
    before = _receipts(deps.repo, "run-*.json")
    r = deps.run([deps.py, "-m", "lab.cli", "next", "--seed", str(seed), "--device", DEVICE],
                 env=_py_env(deps, LAB_NEXT_IDLE_FILE=str(idle)), cwd=deps.repo)
    if r.returncode != 0:
        _withhold(deps)
        return _job("campaign", "failed", "lab next failed; publishing withheld",
                    r.returncode, None, time.monotonic() - t0), False
    v = deps.run([deps.py, "-m", "lab.cli", "verify"], env=_py_env(deps), cwd=deps.repo)
    if v.returncode != 0:
        _withhold(deps)
        return _job("campaign", "failed", "lab verify red; publishing withheld",
                    v.returncode, None, time.monotonic() - t0), False
    secs = time.monotonic() - t0
    if idle.exists():
        why = (idle.read_text(encoding="utf-8").splitlines() or ["declared idle"])[0][:400]
        idle.unlink(missing_ok=True)
        return _job("campaign", "rest", why, 0, None, secs), True
    new = sorted(_receipts(deps.repo, "run-*.json") - before)
    if not new:
        return _job("campaign", "ran-no-receipt", "lab next exited 0 and wrote no receipt",
                    0, None, secs), True
    # The bytes a receipt pins travel in the SAME commit (#210's rule, which lived only
    # in campaign.sh's pass loop — the clock skipped it, so an A07/A02 run here would
    # have pinned box-cache bytes CI cannot find and turned main red, as 2026-12-01
    # did). A refusal withholds the campaign's publish, exactly like campaign.sh.
    cv = deps.run([deps.py, "-m", "lab.cli", "carry-evidence", "--stage"],
                  env=_py_env(deps), cwd=deps.repo)
    if cv.returncode != 0:
        _withhold(deps)
        return _job("campaign", "failed",
                    "carry-evidence refused (pinned inputs cannot travel with the "
                    "receipt); publishing withheld",
                    cv.returncode, None, time.monotonic() - t0), False
    lines = (r.stdout or "").strip().splitlines()
    pick = next((x for x in lines if x.startswith("lab next →")), "lab next ran")
    return _job("campaign", "ran", pick[:300], 0, new[-1], secs), True


def run_selftest(deps: Deps) -> dict:
    t0 = time.monotonic()
    before = _receipts(deps.repo, "selftest-*.json")
    r = deps.run([deps.py, "-m", "lab.cli", "selftest", "--if-due"],
                 env=_py_env(deps), cwd=deps.repo)
    secs = time.monotonic() - t0
    new = sorted(_receipts(deps.repo, "selftest-*.json") - before)
    if "not due" in (r.stdout or "") and not new:
        line = next((x for x in r.stdout.splitlines() if "not due" in x), "not due")
        return _job("selftest", "skipped", f"lab selftest says {line.strip()}",
                    r.returncode, None, secs)
    if new:
        # The verdict lives in the receipt; a red suite is a result, not a failure of
        # the job, and never a gate (campaign.sh's rule, unchanged).
        why = ("suite green" if r.returncode == 0
               else f"suite red (rc={r.returncode}); recorded in its receipt")
        return _job("selftest", "ran", why, r.returncode, new[-1], secs)
    if r.returncode != 0:
        return _job("selftest", "failed", "lab selftest failed and wrote no receipt",
                    r.returncode, None, secs)
    return _job("selftest", "ran-no-receipt", "lab selftest exited 0 and wrote no receipt",
                0, None, secs)


def hunt_budget(deps: Deps, now: datetime) -> tuple[int | None, str]:
    """Minutes for the hunt's soft wall, or None with the reason it gets none."""
    if deps.camgate is None:
        return None, f"cannot read Ember's hours ({deps.camgate_why})"
    nt = next_tick(now)
    deadline = nt - timedelta(minutes=MARGIN_MIN)
    why = f"{MARGIN_MIN} min before the {nt:%H:%M} tick"
    # Ember first: the first minute camgate calls inside (or within MARGIN_MIN of)
    # Ember's hours ends the budget. camgate's own function decides, not a copy.
    t = now.replace(second=0, microsecond=0)
    while t < deadline:
        if deps.camgate.in_ember_hours(t, lead_min=MARGIN_MIN):
            deadline = t
            why = (f"{MARGIN_MIN} min before Ember's hours "
                   f"({getattr(deps.camgate, 'EMBER_HOURS', '?')})")
            break
        t += timedelta(minutes=1)
    minutes = int((deadline - now).total_seconds() // 60) - HUNT_WRAP_MIN
    if minutes > deps.hunt_max_minutes:
        return deps.hunt_max_minutes, f"the hunt's own ceiling ({deps.hunt_max_minutes} min)"
    if minutes < HUNT_MIN_MIN:
        return None, f"only {max(minutes, 0)} min left, ending {why}"
    return minutes, f"clipped to end {why}"


def _slot_supports(deps: Deps, mode: str) -> bool:
    """Does this clone's slot script know ``mode`` (LAB_HUNT_CLOCK / LAB_HUNT_PLAN)?

    A slot from before the clock ignores both variables: in clock mode it would pull,
    commit and push on its own (a second commit), and as a --plan probe it would run
    a real 100-minute hunt. A probe that cannot prove it is read-only is not run."""
    try:
        return mode in (deps.repo / "scripts" / "a05-hunt-slot.sh").read_text(encoding="utf-8")
    except OSError:
        return False


def _slot_env(deps: Deps, **extra) -> dict:
    return {"LAB_HUNT_REPO": str(deps.repo), "LAB_HUNT_PY": deps.py,
            "LAB_HUNT_LAB": str(deps.lab), **extra}


def run_hunt(deps: Deps, now: datetime) -> tuple[dict, list[str]]:
    """(job, paths to stage)."""
    minutes, why = hunt_budget(deps, now)
    if minutes is None:
        return _job("hunt", "skipped", f"no CPU budget: {why}"), []
    if not _slot_supports(deps, "LAB_HUNT_CLOCK"):
        return _job("hunt", "skipped", "scripts/a05-hunt-slot.sh has no clock mode "
                    "(it would commit and push on its own)"), []
    t0 = time.monotonic()
    r = deps.run(["bash", str(deps.repo / "scripts" / "a05-hunt-slot.sh")],
                 env=_slot_env(deps, LAB_HUNT_CLOCK="1", LAB_HUNT_MINUTES=str(minutes)),
                 cwd=deps.repo)
    secs = time.monotonic() - t0
    out = r.stdout or ""
    res = re.search(r"^clock-result: (\S+) ?(.*)$", out, re.M)
    receipt = re.search(r"^clock-receipt: (.+)$", out, re.M)
    dossiers = re.findall(r"^clock-dossier: (.+)$", out, re.M)
    budget = f" [--minutes {minutes}: {why}]"
    if res is None:
        decision = "failed" if r.returncode else "ran-no-receipt"
        return _job("hunt", decision, f"slot printed no clock-result (rc={r.returncode}){budget}",
                    r.returncode, None, secs), []
    decision, reason = res.group(1), res.group(2) + budget
    if decision == "ran" and not receipt:
        decision = "ran-no-receipt"            # done means a receipt
    if decision not in DECISIONS:
        decision = "failed"
    if decision != "ran":
        return _job("hunt", decision, reason, r.returncode, None, secs), []
    rel = _rel(deps.repo, receipt.group(1).strip())
    return (_job("hunt", "ran", reason, r.returncode, rel, secs),
            ["pot.json", rel, *[_rel(deps.repo, d.strip()) for d in dossiers]])


# ── publish ─────────────────────────────────────────────────────────────────

def clock_stamp(deps: Deps, n: int, now: datetime, jobs: list[dict]) -> dict:
    """What this tick proves in public: when it ran, and when the campaign step last
    succeeded. A rest is a success (the planner looked and found nothing); a crash or
    a red verify is not, so a broken planner cannot hide behind a nightly selftest.
    Decisions only: a job's reason can name what else the box was doing."""
    here = next((j["decision"] for j in jobs if j["job"] == "campaign"), None)
    ok = (_iso(now), here) if here in ("ran", "rest") else (None, None)
    if ok[0] is None:
        for rec in ledger_lines(deps.lab):
            for j in rec.get("jobs", []):
                if j.get("job") == "campaign" and j.get("decision") in ("ran", "rest"):
                    ok = (rec.get("started"), j["decision"])
    return {"schema": "windowsill.clock.v1", "tick": n, "at": _iso(now),
            "campaign": {"latest": here, "last_ok_at": ok[0], "last_ok": ok[1]}}


def publish(deps: Deps, n: int, now: datetime, jobs: list[dict],
            campaign_ok: bool, hunt_paths: list[str]) -> dict:
    paths: list[str] = []
    if campaign_ok:
        paths += list(CAMPAIGN_PATHS)
        # evidence/ joins only when carry-evidence staged something there: naming it
        # on a clone with no evidence/ makes `git commit --only` fail (campaign.sh's
        # set_commit_paths, same rule).
        if deps.run(["git", "diff", "--cached", "--quiet", "--", "evidence/"],
                    cwd=deps.repo).returncode != 0:
            paths.append("evidence/")
    st = next((j for j in jobs if j["job"] == "selftest"), None)
    if st and st["receipt"]:
        paths.append(st["receipt"])
    paths += hunt_paths
    paths = list(dict.fromkeys(paths))
    if not paths:
        return {"decision": "nothing", "detail": "no job left anything to publish"}
    add = deps.run(["git", "add", "-A", "--", *paths], cwd=deps.repo)
    if add.returncode != 0:
        deps.run(["git", "reset", "-q", "--", *paths], cwd=deps.repo)
        return {"decision": "failed", "detail": "staging failed"}
    if deps.run(["git", "diff", "--cached", "--quiet", "--", *paths],
                cwd=deps.repo).returncode == 0:
        return {"decision": "nothing", "detail": "nothing changed"}
    # The stamp rides on a commit that is happening anyway; it never causes one.
    stamp = deps.repo / CLOCK_STAMP
    before = stamp.read_bytes() if stamp.exists() else None
    stamp.write_text(json.dumps(clock_stamp(deps, n, now, jobs), indent=2) + "\n",
                     encoding="utf-8")
    paths.append(CLOCK_STAMP)
    deps.run(["git", "add", "--", CLOCK_STAMP], cwd=deps.repo)
    names = [j["job"] for j in jobs if j["decision"] == "ran"] or ["feeds"]
    msg = f"clock: tick {n} {now.date().isoformat()} {'+'.join(names)}"
    c = deps.run(["git", "commit", "-q", "--only", "-m", msg, "--", *paths], cwd=deps.repo)
    if c.returncode != 0:
        # UNSTAGE, always — a pre-loaded index makes the next tick refuse (campaign.sh's rule).
        deps.run(["git", "reset", "-q", "--", *paths], cwd=deps.repo)
        if before is None:
            stamp.unlink(missing_ok=True)
        else:
            stamp.write_bytes(before)
        return {"decision": "failed", "detail": "commit failed; unstaged", "message": msg}
    sha = (deps.run(["git", "rev-parse", "HEAD"], cwd=deps.repo).stdout or "").strip()
    p = deps.run(_campaign_lib(deps, "push_retry"), env=_lib_env(deps), cwd=deps.repo)
    if p.returncode != 0:
        return {"decision": "committed-not-pushed", "commit": sha, "message": msg,
                "detail": "push failed; the next tick's sync carries it"}
    if any(j["job"] == "campaign" and j["decision"] in ("ran", "rest") for j in jobs):
        # campaign.sh's heartbeat (groundskeeper/checks/freshness.py) until cutover step 3.
        try:
            (deps.lab / "campaign.published").touch()
        except OSError:
            pass
    return {"decision": "pushed", "commit": sha, "message": msg}


# ── the tick ────────────────────────────────────────────────────────────────

def _record(deps: Deps, rec: dict) -> dict:
    deps.lab.mkdir(parents=True, exist_ok=True)
    with open(deps.lab / "clock.jsonl", "a", encoding="utf-8") as fh:
        fh.write(json.dumps(rec, sort_keys=True) + "\n")
    return rec


def tick(deps: Deps, plan: bool = False) -> dict:
    if plan:
        return plan_tick(deps)
    try:
        return _tick(deps)
    except Exception as e:  # noqa: BLE001 — every outcome gets a ledger line
        now = _iso(deps.now())
        return _record(deps, {
            "tick": None, "started": now, "ended": now, "gates": [],
            "jobs": [_job(n_, "failed", f"the clock crashed: {type(e).__name__}: {e}")
                     for n_ in JOBS],
            "publish": {"decision": "nothing"},
            "outcome": f"failed: {type(e).__name__}: {e}"})


def _tick(deps: Deps) -> dict:
    started = deps.now()
    rec: dict = {"tick": None, "started": _iso(started), "gates": [], "jobs": [],
                 "publish": {"decision": "nothing"}, "outcome": "ran"}

    def refuse(gate: str, outcome: str, why: str) -> dict:
        rec["gates"].append({"gate": gate, "ok": False, "detail": why})
        rec["jobs"] = [_job(n_, "skipped", f"{outcome} ({why})") for n_ in JOBS]
        rec["outcome"] = outcome
        rec["ended"] = _iso(deps.now())
        return _record(deps, rec)

    with _flock(deps.lab / "clock.lock") as held:
        if not held:
            return refuse("lock", "skipped: previous tick running", "clock.lock is held")
        rec["gates"].append({"gate": "lock", "ok": True, "detail": "clock.lock taken"})
        ok, why = gate_interpreter(deps)
        if not ok:
            return refuse("interpreter", "skipped: interpreter", why)
        rec["gates"].append({"gate": "interpreter", "ok": True, "detail": why})
        ok, why = gate_game(deps)
        if not ok:
            return refuse("game", "skipped: game", why)
        rec["gates"].append({"gate": "game", "ok": True, "detail": why})
        ok, why = gate_network(deps)
        if not ok:
            return refuse("network", "skipped: offline", why)
        rec["gates"].append({"gate": "network", "ok": True, "detail": why})
        ok, why = gate_sync(deps)
        if not ok:
            return refuse("sync", "skipped: sync", why)
        rec["gates"].append({"gate": "sync", "ok": True, "detail": why})

        n = tick_number(deps)
        rec["tick"] = n
        jobs: dict[str, dict] = {}
        campaign_ok = False

        # 1. GPU phase — one lease around all of it, or none of it.
        due, due_why = selftest_due(deps, started)
        if deps.lease is None:
            for name in ("campaign", "selftest"):
                jobs[name] = _job(name, "deferred", f"lease unavailable: {deps.lease_why}")
        else:
            try:
                with deps.lease.hold(LEASE_OWNER, minutes=GPU_LEASE_MIN, wait_s=0):
                    jobs["campaign"], campaign_ok = run_campaign(deps, SEED_BASE + n)
                    jobs["selftest"] = (run_selftest(deps) if due
                                        else _job("selftest", "skipped", due_why))
            except deps.lease.Busy as busy:
                held_by = (deps.lease.read() or {}).get("owner")
                why = f"lease held by {held_by}" if held_by else f"lease busy: {busy}"
                for name in ("campaign", "selftest"):
                    jobs.setdefault(name, _job(name, "deferred", why))

        # 2. CPU phase — no lease, budget clipped.
        jobs["hunt"], hunt_paths = run_hunt(deps, deps.now())

        rec["jobs"] = [jobs[n_] for n_ in JOBS]
        # 3. Publish once.
        rec["publish"] = publish(deps, n, started, rec["jobs"], campaign_ok, hunt_paths)
        rec["ended"] = _iso(deps.now())
        # 4. One ledger line.
        return _record(deps, rec)


# ── --plan: shadow mode ─────────────────────────────────────────────────────

def is_read_only_probe(argv, env) -> bool:
    """The only commands --plan may start. Every one reads; none writes."""
    argv = [str(a) for a in argv]
    line = " ".join(argv)
    if len(argv) >= 2 and argv[1] == "status" and argv[0].endswith("game-yield"):
        return True
    if argv[:1] == ["git"]:
        return argv[1:2] in (["ls-remote"], ["rev-parse"], ["log"], ["status"]) or (
            argv[1:2] == ["diff"] and "--quiet" in argv)
    if "lab.cli" in argv and "next" in argv:
        return "--dry-run" in argv
    if "a05-hunt-slot.sh" in line:
        return bool((env or {}).get("LAB_HUNT_PLAN"))
    return False


def plan_tick(deps: Deps) -> dict:
    """Every gate and job decision. Runs nothing, writes nothing, takes no lock or lease."""
    now = deps.now()
    gates, jobs = [], []
    held = _lock_is_held(deps.lab / "clock.lock")
    gates.append({"gate": "lock", "ok": not held,
                  "detail": "a previous tick holds clock.lock" if held else "clock.lock free"})
    py_ok, py_why = gate_interpreter(deps)
    gates.append({"gate": "interpreter", "ok": py_ok, "detail": py_why})
    ok, why = gate_game(deps)
    gates.append({"gate": "game", "ok": ok, "detail": why})
    online = _online(deps)
    gates.append({"gate": "network", "ok": online,
                  "detail": "origin reachable" if online else
                  f"origin unreachable now (a real tick retries {NET_RETRY_S}s)"})
    ok, why = clone_state(deps)
    gates.append({"gate": "sync", "ok": ok,
                  "detail": f"{why}; would run campaign.sh safe_pull_rebase" if ok else why})
    n = tick_number(deps)

    # GPU phase
    lease_line, lease_free = deps.lease_why, False
    if deps.lease is not None:
        held_lease = deps.lease.read()
        stale = deps.lease.stale_reason(held_lease) if held_lease else None
        lease_free = not held_lease or stale is not None
        lease_line = ("free" if not held_lease else
                      f"held by {held_lease.get('owner')} but stale ({stale})" if stale else
                      f"held by {held_lease.get('owner')}")
    gates.append({"gate": "lease", "ok": lease_free, "detail": lease_line})
    if not py_ok:
        # Every probe below runs on this interpreter: a check that cannot see does
        # not report a plan.
        for name in JOBS:
            jobs.append(_job(name, "unknown", f"not probed: {py_why}"))
    elif lease_free:
        argv = [deps.py, "-m", "lab.cli", "next", "--dry-run"]
        r = deps.run(argv, env=_py_env(deps), cwd=deps.repo)
        pick = [x for x in (r.stdout or "").splitlines() if x.startswith("lab next →")]
        if r.returncode != 0 or not pick:
            jobs.append(_job("campaign", "unknown",
                             f"planner probe failed: `{' '.join(argv[1:])}` (via {deps.py}) "
                             f"rc={r.returncode}: {_last_line(r.stdout)}", r.returncode))
        else:
            resting = pick[-1].startswith("lab next → —")
            jobs.append(_job("campaign", "rest" if resting else "would run",
                             pick[-1] + f" · seed {SEED_BASE + n}; then lab verify",
                             r.returncode))
        due, due_why = selftest_due(deps, now)
        jobs.append(_job("selftest", "would run" if due else "skipped",
                         ("lab selftest --if-due; " if due else "") + due_why))
    else:
        for name in ("campaign", "selftest"):
            jobs.append(_job(name, "deferred", f"lease {lease_line}"))

    # CPU phase
    minutes, why = hunt_budget(deps, now)
    if not py_ok:
        pass                                   # recorded `unknown` above
    elif minutes is None:
        jobs.append(_job("hunt", "skipped", f"no CPU budget: {why}"))
    elif not _slot_supports(deps, "LAB_HUNT_CLOCK"):
        jobs.append(_job("hunt", "skipped", "scripts/a05-hunt-slot.sh has no clock mode "
                         "(it would commit and push on its own)"))
    elif not _slot_supports(deps, "LAB_HUNT_PLAN"):
        jobs.append(_job("hunt", "would run",
                         f"--minutes {minutes} ({why}); sector NOT probed: this clone's "
                         "a05-hunt-slot.sh has no plan mode, and without one the probe "
                         "would be a real hunt"))
    else:
        r = deps.run(["bash", str(deps.repo / "scripts" / "a05-hunt-slot.sh")],
                     env=_slot_env(deps, LAB_HUNT_PLAN="1", LAB_HUNT_MINUTES=str(minutes)),
                     cwd=deps.repo)
        line = next((x for x in (r.stdout or "").splitlines() if x.startswith("clock-plan:")),
                    None)
        if r.returncode != 0 or line is None:
            jobs.append(_job("hunt", "unknown",
                             f"slot probe failed: `bash scripts/a05-hunt-slot.sh` (LAB_HUNT_PLAN=1) "
                             f"rc={r.returncode}: {_last_line(r.stdout)}", r.returncode))
        else:
            jobs.append(_job("hunt", "would run", f"{line[len('clock-plan: '):]} ({why})",
                             r.returncode))
    blocked = [g["gate"] for g in gates if not g["ok"] and g["gate"] != "lease"]
    return {"plan": True, "tick": n, "at": _iso(now), "gates": gates, "jobs": jobs,
            "outcome": (f"would skip: {blocked[0]}" if blocked else
                        "unknown: a probe failed" if any(j["decision"] == "unknown" for j in jobs)
                        else "would run"),
            "next_tick": _iso(next_tick(now))}


def render_plan(rec: dict) -> str:
    out = [f"lab clock · tick {rec['tick']} --plan at {rec['at']} → {rec['outcome']}"]
    for g in rec["gates"]:
        out.append(f"  gate {g['gate']:<8} {'ok ' if g['ok'] else 'NO '} {g['detail']}")
    for j in rec["jobs"]:
        out.append(f"  job  {j['job']:<8} {j['decision']}: {j['reason']}")
    out.append(f"  next tick {rec['next_tick']} · nothing was run or written")
    return "\n".join(out)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="lab.clock", description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    t = sub.add_parser("tick", help="run one tick (or --plan it)")
    t.add_argument("--plan", action="store_true",
                   help="print every decision; run and write nothing")
    t.add_argument("--repo", default=None)
    t.add_argument("--lab", default=None)
    a = ap.parse_args(argv)
    deps = default_deps(a.repo, a.lab)
    if a.plan:
        print(render_plan(plan_tick(deps)))
        return 0
    print(json.dumps(tick(deps), indent=1, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
