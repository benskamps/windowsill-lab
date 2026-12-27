"""The lab clock (docs/design/lab-clock.md): one timer, one lock, one ledger.

Every seam is injected: the subprocess runner, the GPU lease, Ember's hours, the
wall clock and sleep. No GPU, no network, no real git push, no systemd. The fake
runner records every command, so a test can say exactly what a tick ran — and
``--plan`` can be held to "read-only probes, nothing else".
"""
from __future__ import annotations

import fcntl
import json
import sys
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

import pytest

from lab import clock

# ── fakes ───────────────────────────────────────────────────────────────────


class Done:
    def __init__(self, rc=0, out=""):
        self.returncode, self.stdout = rc, out


class FakeBox:
    """Stands in for every subprocess a tick may start.

    ``next_mode``: receipt | rest | fail | noreceipt.  ``hunt_mode``: receipt |
    budget | fail.  Receipts are real files under the tmp repo, so the clock's
    own receipt detection is what gets tested, not a flag.
    """

    def __init__(self, repo: Path, *, yielding=False, online=True, sync_ok=True,
                 next_mode="receipt", hunt_mode="receipt", selftest_mode="receipt",
                 log_subjects="campaign: pass 345 2026-12-01 seed=1345", dry_rc=0,
                 carry_mode="nothing"):
        self.repo = repo
        self.carry_mode = carry_mode      # nothing | carried | refused
        self.dry_rc = dry_rc
        self.yielding, self.online, self.sync_ok = yielding, online, sync_ok
        self.next_mode, self.hunt_mode = next_mode, hunt_mode
        self.selftest_mode = selftest_mode
        self.log_subjects = log_subjects
        self.calls: list[tuple[list[str], dict]] = []
        self.staged: list[str] = []
        self.dirty: set[str] = set()      # what a real `git add` would find changed
        self.commits: list[str] = []

    def argvs(self):
        return [a for a, _ in self.calls]

    def ran(self, needle: str) -> bool:
        """Matches command WORDS, never the tmp paths (named after the test)."""
        words = needle.split()
        return any(any(a[i:i + len(words)] == words for i in range(len(a)))
                   # a `bash -c` script body is one word; paths are never searched
                   or any(needle in w for w in a if not w.startswith("/"))
                   for a in self.argvs())

    def __call__(self, argv, env=None, cwd=None, timeout=None):
        argv = [str(a) for a in argv]
        env = dict(env or {})
        self.calls.append((argv, env))
        line = " ".join(argv)
        if argv[:2] == ["game-yield", "status"]:
            return Done(0, "YIELDING since 2026-12-01 21:00: Steam game\n" if self.yielding
                        else "not yielding: LLM work runs normally\n")
        if "ls-remote" in argv:
            return Done(0 if self.online else 128, "abc\tHEAD\n" if self.online else "")
        if argv[0] == "git":
            return self._git(argv[1:])
        if "safe_pull_rebase" in line:
            return Done(0 if self.sync_ok else 1)
        if "push_retry" in line:
            return Done(0)
        if "withhold_pass" in line:
            return Done(0)
        if "lab.cli" in argv and "next" in argv:
            return self._next(argv, env)
        if "lab.cli" in argv and "verify" in argv:
            return Done(0, "verify: all green\n")
        if "lab.cli" in argv and "carry-evidence" in argv:
            if self.carry_mode == "refused":
                return Done(1, "carry-evidence: REFUSED A07 Callisto: no box file matches\n")
            if self.carry_mode == "carried":
                self.dirty.add("evidence/")
                self.staged.append("evidence/")
                return Done(0, "carried A07 Callisto -> evidence/a07/55a417e9a67c/\n")
            return Done(0, "carry-evidence: nothing to carry\n")
        if "lab.cli" in argv and "selftest" in argv:
            if self.selftest_mode == "receipt":
                p = self.repo / "reports/receipts/selftest-2026-12-01-2105-linux-rocm.json"
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text("{}", encoding="utf-8")
                self.dirty.add(str(p.relative_to(self.repo)))
                return Done(0, f"lab selftest · due\n  receipt: {p}\n")
            return Done(0, "lab selftest · not due — the suite already ran today\n")
        if "a05-hunt-slot.sh" in line:
            return self._hunt(env)
        raise AssertionError(f"unexpected command: {line}")

    def _git(self, args):
        if args[:2] == ["rev-parse", "--abbrev-ref"]:
            return Done(0, "main\n")
        if args[:1] == ["rev-parse"]:
            return Done(0, "deadbeef\n")
        if args[:1] == ["diff"]:
            return Done(1 if (self.staged and "--cached" in args) else 0)
        if args[:1] == ["add"]:
            self.staged += [a for a in args[1:] if a in self.dirty]
            return Done(0)
        if args[:1] == ["commit"]:
            self.commits.append(args[args.index("-m") + 1])
            self.staged = []
            return Done(0)
        if args[:1] == ["reset"]:
            self.staged = []
            return Done(0)
        if args[:1] == ["log"]:
            return Done(0, self.log_subjects + "\n")
        if args[:1] == ["status"]:
            return Done(0, "")
        raise AssertionError(f"unexpected git: {args}")

    def _next(self, argv, env):
        if "--dry-run" in argv:
            if self.dry_rc:
                return Done(self.dry_rc, "bash: line 1: py: command not found")
            return Done(0,"lab next → M05: would run `lab m05` (prereg-due)\n")
        if self.next_mode == "fail":
            return Done(1, "Traceback: boom\n")
        if self.next_mode == "rest":
            Path(env["LAB_NEXT_IDLE_FILE"]).write_text(
                "canaries only and today's canary already ran (rest)\n", encoding="utf-8")
            return Done(0, "lab next → —: nothing to run\n")
        if self.next_mode == "receipt":
            p = self.repo / "reports/receipts/run-2026-12-01-1500-m05.json"
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text("{}", encoding="utf-8")
            self.dirty |= {"pot.json", "physics-latest.json", "reports/"}
        return Done(0, "lab next → M05: running `lab m05`\n")

    def _hunt(self, env):
        if env.get("LAB_HUNT_PLAN"):
            return Done(0, "clock-plan: sector 30\n")
        if self.hunt_mode == "receipt":
            p = self.repo / "reports/hunts/hunt-2026-12-01-s30.json"
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text("{}", encoding="utf-8")
            self.dirty |= {"pot.json", "reports/hunts/hunt-2026-12-01-s30.json"}
            return Done(0, f"clock-result: ran graded check_a05 True\nclock-receipt: {p}\n")
        if self.hunt_mode == "budget":
            return Done(0, "clock-result: ran-no-receipt soft budget stop; checkpoint banked\n")
        return Done(1, "clock-result: failed runner exit 1\n")


class FakeLease:
    """gpu_lease's surface: Busy, hold(), read()."""

    class Busy(Exception):
        pass

    def __init__(self, holder=None):
        self.holder = holder
        self.holds: list[dict] = []

    def read(self):
        return {"owner": self.holder, "pid": 4242, "started": "2026-12-01T08:00:00Z"} \
            if self.holder else None

    def stale_reason(self, lease, *a, **k):
        return None

    @contextmanager
    def hold(self, owner, need_mb=0, minutes=60, wait_s=0, **_):
        if self.holder:
            raise self.Busy(f"GPU lease held by {self.holder} (pid 4242) since 2026-12-01T08:00:00Z")
        self.holds.append({"owner": owner, "wait_s": wait_s, "minutes": minutes})
        yield "token"


class FakeCamgate:
    """camgate's surface: EMBER_HOURS and in_ember_hours(now, lead_min)."""
    EMBER_HOURS = "07:00-08:00,20:00-21:00"

    @staticmethod
    def in_ember_hours(now=None, lead_min=0, hours=EMBER_HOURS):
        from datetime import timedelta
        for w in hours.split(","):
            s, e = (datetime.combine(now.date(), datetime.strptime(t, "%H:%M").time())
                    for t in w.split("-"))
            if s - timedelta(minutes=lead_min) <= now < e:
                return True
        return False


@pytest.fixture
def box(tmp_path):
    repo, lab = tmp_path / "repo", tmp_path / "lab"
    (repo / "reports/receipts").mkdir(parents=True)
    (repo / "reports/hunts").mkdir(parents=True)
    (repo / "scripts").mkdir()
    # The slot itself is faked; the clock only reads it to see which modes it knows.
    (repo / "scripts/a05-hunt-slot.sh").write_text(
        "# knows LAB_HUNT_CLOCK and LAB_HUNT_PLAN\n", encoding="utf-8")
    lab.mkdir()

    def make(now=datetime(2026, 12, 1, 15, 0, 5), lease=None, camgate=FakeCamgate,
             hunt_max_minutes=100, py=sys.executable, **fake):
        runner = FakeBox(repo, **fake)
        deps = clock.Deps(repo=repo, lab=lab, py=py, now=lambda: now, run=runner,
                          lease=lease if lease is not None else FakeLease(),
                          camgate=camgate, sleep=lambda s: None,
                          hunt_max_minutes=hunt_max_minutes)
        return deps, runner
    make.repo, make.lab = repo, lab
    return make


def ledger(lab: Path) -> list[dict]:
    p = lab / "clock.jsonl"
    return [json.loads(x) for x in p.read_text().splitlines() if x.strip()] if p.exists() else []


def job(rec, name):
    return next(j for j in rec["jobs"] if j["job"] == name)


# ── gates: each refuses and records the refusal ─────────────────────────────

def test_a_held_lock_skips_the_tick_and_records_it(box):
    deps, runner = box()
    with open(box.lab / "clock.lock", "a") as held:
        fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
        rec = clock.tick(deps)
    assert rec["outcome"] == "skipped: previous tick running"
    assert not runner.ran("-m lab.cli") and not any("a05-hunt-slot.sh" in " ".join(a) for a in runner.argvs())
    lines = ledger(box.lab)
    assert len(lines) == 1 and lines[0]["outcome"] == "skipped: previous tick running"
    assert {j["decision"] for j in lines[0]["jobs"]} == {"skipped"}


def test_a_yielding_game_skips_the_tick_and_records_it(box):
    deps, runner = box(yielding=True)
    rec = clock.tick(deps)
    assert rec["outcome"] == "skipped: game"
    assert not runner.ran("-m lab.cli") and not runner.ran("ls-remote")
    assert ledger(box.lab)[0]["outcome"] == "skipped: game"


def test_offline_skips_the_tick_after_retrying_for_two_minutes(box):
    deps, runner = box(online=False)
    rec = clock.tick(deps)
    assert rec["outcome"] == "skipped: offline"
    tries = sum("ls-remote" in a for a in runner.argvs())
    assert tries == clock.NET_RETRY_S // clock.NET_RETRY_EVERY_S + 1
    assert not runner.ran("safe_pull_rebase") and not runner.ran("-m lab.cli")
    assert ledger(box.lab)[0]["outcome"] == "skipped: offline"


# ── the lease ───────────────────────────────────────────────────────────────

def test_a_busy_lease_defers_the_whole_gpu_phase_and_the_cpu_phase_still_runs(box):
    deps, runner = box(now=datetime(2026, 12, 1, 21, 0, 5),
                       lease=FakeLease(holder="ember-climb"))
    rec = clock.tick(deps)
    for name in ("campaign", "selftest"):
        assert job(rec, name)["decision"] == "deferred"
        assert job(rec, name)["reason"] == "lease held by ember-climb"
    assert not runner.ran("-m lab.cli")          # no partial GPU run
    hunt = job(rec, "hunt")
    assert hunt["decision"] == "ran" and hunt["receipt"].endswith("hunt-2026-12-01-s30.json")


def test_the_gpu_phase_takes_one_lease_with_no_wait(box):
    lease = FakeLease()
    deps, runner = box(now=datetime(2026, 12, 1, 21, 0, 5), lease=lease)
    clock.tick(deps)
    assert lease.holds == [{"owner": "windowsill-clock", "wait_s": 0,
                            "minutes": lease.holds[0]["minutes"]}]


# ── the CPU budget ──────────────────────────────────────────────────────────

def _hunt_minutes(runner):
    envs = [e for a, e in runner.calls if "a05-hunt-slot.sh" in " ".join(a)]
    assert len(envs) == 1
    return int(envs[0]["LAB_HUNT_MINUTES"])


def test_the_cpu_budget_clips_before_the_next_tick(box):
    deps, runner = box(now=datetime(2026, 12, 1, 9, 0, 0), hunt_max_minutes=10_000)
    clock.tick(deps)
    m = _hunt_minutes(runner)
    # 09:00 tick: the next tick is 15:00; finish (budget + wrap) 10 min before it.
    assert m == 6 * 60 - clock.MARGIN_MIN - clock.HUNT_WRAP_MIN
    assert m + clock.HUNT_WRAP_MIN <= 6 * 60 - 10


def test_the_cpu_budget_clips_before_embers_evening_hour(box):
    deps, runner = box(now=datetime(2026, 12, 1, 15, 0, 0), hunt_max_minutes=10_000)
    clock.tick(deps)
    m = _hunt_minutes(runner)
    # 15:00 tick: Ember's 20:00 hour comes before the 21:00 tick.
    assert m == 5 * 60 - clock.MARGIN_MIN - clock.HUNT_WRAP_MIN
    assert m + clock.HUNT_WRAP_MIN <= 5 * 60 - 10


def test_the_cpu_budget_is_capped_by_the_hunts_own_ceiling(box):
    deps, runner = box(now=datetime(2026, 12, 1, 9, 0, 0), hunt_max_minutes=100)
    clock.tick(deps)
    assert _hunt_minutes(runner) == 100


def test_embers_hours_unreadable_skips_the_hunt_not_the_tick(box):
    deps, runner = box(camgate=None)
    rec = clock.tick(deps)
    assert job(rec, "hunt")["decision"] == "skipped"
    assert "Ember" in job(rec, "hunt")["reason"]
    assert not any("a05-hunt-slot.sh" in " ".join(a) for a in runner.argvs())
    assert job(rec, "campaign")["decision"] == "ran"


# ── selftest cadence ────────────────────────────────────────────────────────

@pytest.mark.parametrize("hh", [3, 9, 15])
def test_selftest_does_not_run_before_21(box, hh):
    deps, runner = box(now=datetime(2026, 12, 1, hh, 0, 5))
    rec = clock.tick(deps)
    assert not runner.ran("lab.cli selftest")
    assert job(rec, "selftest")["decision"] == "skipped"


def test_selftest_runs_in_the_first_tick_at_or_after_21_once_per_day(box):
    deps, runner = box(now=datetime(2026, 12, 1, 21, 0, 5))
    rec = clock.tick(deps)
    assert runner.ran("lab.cli selftest --if-due")
    st = job(rec, "selftest")
    assert st["decision"] == "ran" and "selftest-2026-12-01" in st["receipt"]
    # A second tick the same local evening does not run it again.
    deps2, runner2 = box(now=datetime(2026, 12, 1, 23, 30, 0))
    rec2 = clock.tick(deps2)
    assert not runner2.ran("lab.cli selftest")
    assert job(rec2, "selftest")["decision"] == "skipped"
    # The next local day it is due again.
    deps3, runner3 = box(now=datetime(2026, 12, 2, 21, 0, 5))
    clock.tick(deps3)
    assert runner3.ran("lab.cli selftest --if-due")


# ── one commit, one ledger line ─────────────────────────────────────────────

def test_one_commit_per_tick_carrying_every_jobs_receipt(box):
    deps, runner = box(now=datetime(2026, 12, 1, 21, 0, 5))
    rec = clock.tick(deps)
    assert len(runner.commits) == 1
    assert runner.commits[0] == "clock: tick 346 2026-12-01 campaign+selftest+hunt"
    assert runner.ran("push_retry")
    assert rec["publish"]["decision"] == "pushed"
    staged_by_add = " ".join(" ".join(a) for a in runner.argvs() if a[:2] == ["git", "add"])
    assert "reports/hunts/hunt-2026-12-01-s30.json" in staged_by_add
    assert "selftest-" in staged_by_add and "pot.json" in staged_by_add


def _commit_paths(runner):
    c = next(a for a in runner.argvs() if a[:2] == ["git", "commit"])
    return c[c.index("--") + 1:]


def test_carried_evidence_travels_in_the_tick_commit(box):
    """Seen missing 2026-12-02: #210 put carry-evidence in campaign.sh's pass loop,
    but the clock runs its own campaign step and never called it."""
    deps, runner = box(carry_mode="carried")
    rec = clock.tick(deps)
    assert runner.ran("carry-evidence --stage")
    assert job(rec, "campaign")["decision"] == "ran"
    assert "evidence/" in _commit_paths(runner)


def test_no_evidence_path_in_the_commit_when_nothing_was_carried(box):
    deps, runner = box()
    clock.tick(deps)
    assert runner.ran("carry-evidence --stage")
    assert "evidence/" not in _commit_paths(runner)


def test_a_refused_carry_withholds_the_campaign_but_the_hunt_still_publishes(box):
    deps, runner = box(carry_mode="refused")
    rec = clock.tick(deps)
    camp = job(rec, "campaign")
    assert camp["decision"] == "failed" and "carry-evidence refused" in camp["reason"]
    assert runner.ran("withhold_pass")
    paths = _commit_paths(runner)
    # The campaign's paths are withheld; pot.json may still travel with the hunt,
    # which re-derives it from its own receipt.
    assert "reports/" not in paths and "physics-latest.json" not in paths
    assert "reports/hunts/hunt-2026-12-01-s30.json" in paths


def test_a_resting_campaign_carries_nothing(box):
    deps, runner = box(next_mode="rest")
    clock.tick(deps)
    assert not runner.ran("carry-evidence")


def test_the_seed_continues_the_campaign_counter(box):
    deps, runner = box()
    clock.tick(deps)
    nxt = next(a for a in runner.argvs() if "next" in a and "lab.cli" in a)
    assert nxt[nxt.index("--seed") + 1] == str(clock.SEED_BASE + 346)


def _stamp(box):
    return json.loads((box.repo / clock.CLOCK_STAMP).read_text(encoding="utf-8"))


def test_a_resting_day_still_commits_proof_that_the_planner_works(box):
    deps, runner = box(now=datetime(2026, 12, 1, 21, 0, 5), next_mode="rest", hunt_mode="budget")
    clock.tick(deps)
    assert clock.CLOCK_STAMP in _commit_paths(runner)
    c = _stamp(box)["campaign"]
    assert (c["latest"], c["last_ok"]) == ("rest", "rest")
    assert c["last_ok_at"].startswith("2026-12-01T21:00:05")


def test_a_failing_campaign_keeps_its_last_success_in_the_stamp(box):
    """The selftest still commits, so the stamp must not call the lab healthy."""
    clock.tick(box(now=datetime(2026, 12, 1, 15, 0, 5), next_mode="rest", hunt_mode="budget")[0])
    deps, runner = box(now=datetime(2026, 12, 2, 21, 0, 5), next_mode="fail", hunt_mode="budget")
    clock.tick(deps)
    assert clock.CLOCK_STAMP in _commit_paths(runner)
    c = _stamp(box)["campaign"]
    assert c["latest"] == "failed" and c["last_ok_at"].startswith("2026-12-01T15:00:05")


def test_a_failed_commit_leaves_no_stamp_behind(box):
    deps, runner = box()
    real = runner._git
    runner._git = lambda a: clock.Done(1) if a[:1] == ["commit"] else real(a)
    rec = clock.tick(deps)
    assert rec["publish"]["decision"] == "failed"
    assert not (box.repo / clock.CLOCK_STAMP).exists()


def test_a_tick_with_nothing_to_publish_makes_no_commit(box):
    deps, runner = box(next_mode="rest", hunt_mode="budget")
    rec = clock.tick(deps)
    assert runner.commits == []
    assert rec["publish"]["decision"] == "nothing"


@pytest.mark.parametrize("next_mode,hunt_mode,want_campaign,want_hunt", [
    ("receipt", "receipt", "ran", "ran"),
    ("rest", "budget", "rest", "ran-no-receipt"),
    ("noreceipt", "fail", "ran-no-receipt", "failed"),
    ("fail", "receipt", "failed", "ran"),
])
def test_a_ledger_line_for_every_outcome(box, next_mode, hunt_mode, want_campaign, want_hunt):
    deps, runner = box(next_mode=next_mode, hunt_mode=hunt_mode)
    clock.tick(deps)
    (line,) = ledger(box.lab)
    assert set(line) >= {"tick", "started", "ended", "gates", "jobs"}
    assert job(line, "campaign")["decision"] == want_campaign
    assert job(line, "hunt")["decision"] == want_hunt
    for j in line["jobs"]:
        assert set(j) >= {"job", "decision", "reason", "rc", "receipt", "seconds"}
        assert j["decision"] in clock.DECISIONS
        if j["decision"] == "ran":
            assert j["receipt"]                       # done means a receipt
        if j["decision"] == "ran-no-receipt":
            assert j["receipt"] is None
    if want_campaign == "failed":
        assert runner.ran("withhold_pass")


# ── --plan writes nothing ───────────────────────────────────────────────────

def _snapshot(*roots):
    out = {}
    for root in roots:
        for p in sorted(Path(root).rglob("*")):
            if p.is_file():
                out[str(p)] = (p.stat().st_mtime_ns, p.read_bytes())
    return out


def test_plan_writes_nothing_and_runs_only_read_only_probes(box):
    lease = FakeLease()
    deps, runner = box(now=datetime(2026, 12, 1, 21, 0, 5), lease=lease)
    before = _snapshot(box.repo, box.lab)
    rec = clock.tick(deps, plan=True)
    assert _snapshot(box.repo, box.lab) == before
    assert not (box.lab / "clock.jsonl").exists() and not (box.lab / "clock.lock").exists()
    assert lease.holds == []
    for argv, env in runner.calls:
        assert clock.is_read_only_probe(argv, env), f"not a read-only probe: {argv}"
    assert runner.commits == [] and runner.staged == []
    names = {j["job"]: j for j in rec["jobs"]}
    assert set(names) == {"campaign", "selftest", "hunt"}
    assert all(j["decision"].startswith("would") or j["decision"] in clock.PLAN_DECISIONS
               for j in rec["jobs"])
    text = clock.render_plan(rec)
    assert "game" in text and "lease" in text and "hunt" in text


def test_read_only_probe_list_refuses_writers():
    assert not clock.is_read_only_probe(["git", "commit", "-m", "x"], {})
    assert not clock.is_read_only_probe(["git", "add", "pot.json"], {})
    assert not clock.is_read_only_probe(["bash", "-c", "safe_pull_rebase"], {})
    assert not clock.is_read_only_probe(["py", "-m", "lab.cli", "next", "--seed", "1"], {})
    assert not clock.is_read_only_probe(["bash", "scripts/a05-hunt-slot.sh"], {})
    assert clock.is_read_only_probe(["py", "-m", "lab.cli", "next", "--dry-run"], {})
    assert clock.is_read_only_probe(["bash", "scripts/a05-hunt-slot.sh"], {"LAB_HUNT_PLAN": "1"})


# ── the units (repo copies) and the camgate import ─────────────────────────

ROOT = Path(__file__).resolve().parents[1]


def test_timer_fires_on_the_clocks_hours_with_no_catch_up():
    timer = (ROOT / "scripts" / "windowsill-clock.timer").read_text(encoding="utf-8")
    hours = ",".join(f"{h:02d}" for h in clock.HOURS)
    assert f"OnCalendar=*-*-* {hours}:00:00" in timer
    assert "Persistent=false" in timer


def test_service_is_a_oneshot_with_no_boot_pass():
    svc = (ROOT / "scripts" / "windowsill-clock.service").read_text(encoding="utf-8")
    assert "Type=oneshot" in svc
    assert "[Install]" not in svc.splitlines()         # only the timer starts it
    assert "%h/projects/windowsill-lab/scripts/lab-clock.sh tick" in svc
    assert "Environment=LAB_NEXT_SKIP=A05" in svc
    assert "LAB_CLOCK_GPU_LEASE=%h/projects/personal-infra/flywheel/gpu_lease.py" in svc
    assert "LAB_CLOCK_CAMGATE=%h/projects/personal-infra/cam/camgate.py" in svc
    assert "/home/" not in svc


def test_embers_hours_are_imported_from_camgate_not_copied(monkeypatch):
    camgate = Path.home() / "projects/personal-infra/cam/camgate.py"
    if not camgate.exists():
        pytest.skip("personal-infra's camgate.py is not on this box")
    monkeypatch.setenv("LAB_CLOCK_CAMGATE", str(camgate))
    monkeypatch.delenv("LAB_CLOCK_GPU_LEASE", raising=False)
    deps = clock.default_deps(repo=ROOT, lab=ROOT / "nonexistent-lab")
    assert deps.camgate is not None and deps.camgate.__file__ == str(camgate)
    assert deps.lease is None and "LAB_CLOCK_GPU_LEASE" in deps.lease_why
    # No copy of the hours lives in the clock.
    assert "20:00-21:00" not in (ROOT / "src/lab/clock.py").read_text(encoding="utf-8")


def test_plan_reports_unknown_when_the_planner_probe_fails(box):
    """A check that could not see must not report a plan (rc=127: no interpreter)."""
    deps, runner = box(dry_rc=127)
    plan = clock.tick(deps, plan=True)
    c = job(plan, "campaign")
    assert c["decision"] == "unknown" and c["rc"] == 127
    assert "rc=127" in c["reason"] and "next --dry-run" in c["reason"]
    assert "command not found" in c["reason"]                 # the output's last line
    assert "would run" not in c["reason"]


def test_a_real_tick_whose_planner_cannot_start_is_failed_not_ran(box):
    deps, runner = box(next_mode="fail")
    rec = clock.tick(deps)
    assert job(rec, "campaign")["decision"] == "failed"


@pytest.mark.parametrize("plan", [False, True])
def test_a_missing_interpreter_is_refused_with_a_clear_reason(box, plan):
    missing = str(box.repo / ".venv/bin/python3")             # the unit's interpreter, absent
    deps, runner = box(py=missing)
    rec = clock.tick(deps, plan=plan)
    gate = next(g for g in rec["gates"] if g["gate"] == "interpreter")
    assert gate["ok"] is False and missing in gate["detail"]
    assert not runner.ran("-m lab.cli")                       # no probe, no job, started
    assert not any("a05-hunt-slot.sh" in " ".join(a) for a in runner.argvs())
    if plan:
        assert rec["outcome"] == "would skip: interpreter"
        assert job(rec, "campaign")["decision"] == "unknown"
    else:
        assert rec["outcome"] == "skipped: interpreter"
        assert ledger(box.lab)[-1]["outcome"] == "skipped: interpreter"


def test_default_interpreter_is_the_repos_venv(monkeypatch, tmp_path):
    monkeypatch.delenv("LAB_CLOCK_PY", raising=False)
    deps = clock.default_deps(repo=tmp_path, lab=tmp_path / "lab")
    assert deps.py == str(tmp_path / ".venv/bin/python3")


def test_a_slot_without_clock_or_plan_mode_is_never_started(box):
    """A pre-clock slot ignores LAB_HUNT_CLOCK / LAB_HUNT_PLAN: in a tick it would
    commit and push on its own, and as a --plan probe it would run a real hunt."""
    (box.repo / "scripts/a05-hunt-slot.sh").write_text("# an old slot\n", encoding="utf-8")
    deps, runner = box()
    rec = clock.tick(deps)
    assert job(rec, "hunt")["decision"] == "skipped"
    assert "no clock mode" in job(rec, "hunt")["reason"]
    deps, runner = box()
    plan = clock.tick(deps, plan=True)
    assert job(plan, "hunt")["decision"] == "skipped"
    assert not any("a05-hunt-slot.sh" in " ".join(a) for a in runner.argvs())
