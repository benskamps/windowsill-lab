"""Shared curriculum capabilities.

This module is deliberately import-light (stdlib only). Both the scheduler and
the public snapshot need to know whether an open milestone has an implemented
runner; one small registry keeps that operational fact from drifting between
them. The portfolio ROTATION and its hardware gates live here for the same
reason: selection facts shared by every box must have exactly one committed
home (docs/investigations/2026-08-01-portfolio-rotation.md).
"""
import math
import os
import statistics
from collections.abc import Callable, Iterable, Mapping, Sequence
from datetime import datetime, timezone
from pathlib import Path

RUNNERS = {
    "M01": "run",
    "M02": "m02",
    "M03": "m03",
    "M04": "m04",
    "M05": "m05",
    "M06": "m06",
    "M07": "m07",
    "M08": "m08",
    "M09": "m09",
    "M10": "m10",
    "M11": "m11",
    "M12": "m12",
    "M13": "m13",
    "M14": "m14",
    "M15": "m15",
    "M16": "m16",
    "M17": "m17",
    "M18": "m18",
    "K01": "k01",
    "K02": "k02",
    # K03's runner landed 2026-08-15 (the forlorn-pots session): the gated
    # two-branch linear-response measurement the 2026-08-08 estimator assay
    # specified. ~45-60 min of NumPy CPU — K02's wall-clock class.
    "K03": "k03",
    # K04's runner landed 2026-08-22: event-driven Mirollo–Strogatz fireflies,
    # graded against the almost-sure synchronization THEOREM plus an ε=0
    # null. Seconds of NumPy CPU — the cheapest turn on the shelf.
    "K04": "k04",
    "C01": "c01",
    # C03's runner landed 2026-09-09: the OEIS b-file extension
    # instrument (reproduce -> cross-verify -> price the reach ->
    # extend). Registered because an OPEN milestone with no runner is
    # invisible to plan_turn: the frontier class outscores every canary
    # and then never gets to, because a runnerless candidate is skipped
    # before it is ever scored. C02/C04/A06/I02/I03/B01/B02 are still in
    # that state and are the rest of this reconcile.
    "C03": "c03",
    "C05": "c05",
    "A01": "a01",
    "A03": "a03",
    "A04": "a04",
    "A02": "a02",
    "P01": "p01",
    "A07": "a07",
    # A05's runner is the survey driver: a bounded, checkpointed, resumable
    # hunt slice (scripts/a05_hunt.py via `lab hunt`). Registered 2026-08-15 —
    # until then the planner's survey-slot special case carried dispatch and
    # the groundskeeper flagged "frontier A05 has NO RUNNER while the pipeline
    # is active". Dispatch is gated by _a05_survey_gate below: a box hunts
    # only its assigned sector lane, and only while committed receipts show
    # remaining coverage there.
    "A05": "hunt",
    "I01": "i01",
}

# Options injected by an unattended scheduler are not universal experiment
# arguments.  Keeping the capability contract beside RUNNERS prevents `lab
# next --seed … --device …` from aborting C01/A01/I01 or M17 at argparse.
_SEEDED_AND_DEVICE = frozenset({"seed", "device"})
RUNNER_SCHEDULER_OPTIONS = {
    **{f"M{i:02d}": _SEEDED_AND_DEVICE for i in range(1, 17)},
    "M17": frozenset({"seed"}),
    "M18": frozenset({"seed", "device"}),
    "K01": frozenset({"seed"}),
    # K03 accepts a scheduler seed (it varies the shared initial condition);
    # --device would abort at its argparse (NumPy CPU only).
    "K03": frozenset({"seed"}),
    # K04 accepts a scheduler seed (it re-draws the 200 initial conditions);
    # --device would abort at its argparse (NumPy CPU only).
    "K04": frozenset({"seed"}),
    # K02 sweeps a LADDER of population sizes over a fixed set of initial
    # conditions (`--seeds`), so a scheduler's single `--seed` is not a thing it
    # can accept — the seed set is part of the measurement's identity.
    "K02": frozenset(),
    "C01": frozenset(),
    "A01": frozenset(),
    # A03 pins its own event, band and chirp-mass grid; a scheduler seed would
    # not change the measurement, only pretend to.
    "A03": frozenset(),
    # A04 has taken `--seed` since it landed (2026-08-08): it is the
    # consistent-hash key that picks which sector targets join the sample (the
    # known planets are always added). Until 2026-12-01 it was listed here as
    # seedless, so every scheduled A04 searched the SAME 24 targets under the
    # default 2026 while the campaign claimed a fresh seed per pass.
    "A04": frozenset({"seed"}),
    # The hunt driver names its own seed and slice; scheduler --seed/--device
    # would abort at its argparse.
    "A05": frozenset(),
    "I01": frozenset(),
    # No seed parameter at all, listed so the gap is explicit rather than an
    # absent key (tests/test_scheduler_seed.py holds this table to argparse):
    #   C03, C05  exact integer arithmetic, nothing random to seed;
    #   A07       a deterministic fit to cached JPL Horizons bytes;
    #   A02       a fixed per-target control seed (1000 + index) inside
    #             a02.run_a02, no CLI flag; `lab a02` takes no arguments;
    #   P01       fixed per-sequence search seeds (1000/2000/3000 + i) inside
    #             p01.run_p01, no CLI flag; `lab p01` takes no arguments.
    # A scheduled run of any of these is a REPEAT of the same computation, not
    # an independent sample; its receipt now says so (``scheduler.seed_applied``).
    "C03": frozenset(),
    "C05": frozenset(),
    "A07": frozenset(),
    "A02": frozenset(),
    "P01": frozenset(),
}

#: Runners whose argparse would ACCEPT ``--seed`` but must not get the
#: scheduler's. K02's flag is ``--seeds`` (the ensemble size), and argparse's
#: prefix matching would silently read ``--seed 1346`` as 1346 ensemble members.
SCHEDULER_SEED_REFUSED: dict[str, str] = {
    "K02": "`--seed` would prefix-match `--seeds`, the ensemble SIZE",
}


def scheduler_option_values(args: Sequence[str]) -> dict:
    """The ``--seed``/``--device`` values a scheduler put on ``lab next``.

    ``{"seed": int, "device": str}`` with only the keys present. A seed that
    is not an integer is kept as its string: recorded as given, never invented.
    """
    values: dict = {}
    i = 0
    while i < len(args):
        arg = args[i]
        for name in ("seed", "device"):
            if arg.startswith(f"--{name}="):
                values[name] = arg.split("=", 1)[1]
            elif arg == f"--{name}" and i + 1 < len(args):
                values[name] = args[i + 1]
        i += 1
    if "seed" in values:
        try:
            values["seed"] = int(values["seed"])
        except (TypeError, ValueError):
            pass
    return values


# ── Pre-registered runs (planner v4, 2026-11-30) ─────────────────────────────
#
# A pre-registration names ONE graded run: "the first <experiment> receipt
# committed after this file's commit". Until that receipt lands the
# measurement the prereg exists for has not happened, so the planner owes it a
# turn. Before v4 it could never pay it: RUNNERS maps one milestone to one
# subcommand, M05 -> `m05` (triangular), so `lab m05-hex` was unreachable from
# the scheduler and the honeycomb half sat unrun from 2026-08-12 until the
# 2026-11-29 prereg said so in writing.
#
# Each entry is the machine-readable twin of a committed prereg file:
#   milestone          whose lane/hardware gate applies and whose receipt slug
#                      the run writes
#   command            the `lab` subcommand the prereg names
#   experiment         the receipt `experiment` tag that answers it
#   prereg             the committed prereg file (relative to the repo root)
#   registered_at      that file's COMMIT time, UTC: a receipt stamped strictly
#                      after it is the graded run and retires the entry
#   scheduler_options  the scheduler knobs the prereg permits; everything else
#                      is dropped so the run is the one the prereg describes
#                      (M05's names "shipped defaults ... seed 42", so a
#                      campaign `--seed base+N` must NOT reach it)
#
# The candidate id (the dict key) is never a MILESTONES.md id. An entry
# retires itself: once its graded receipt is committed the candidate never
# appears again, so a prereg buys exactly one turn, never a carousel.
PREREG_RUNS: dict[str, dict] = {
    "M05-HEX": {
        "milestone": "M05",
        "command": "m05-hex",
        "experiment": "M05-hexagonal",
        "prereg": "docs/preregistrations/2026-11-29-m05.md",
        # f8280ec, 2026-11-29 23:04:34 -0500
        "registered_at": "2026-11-30T04:04:34+00:00",
        "scheduler_options": frozenset({"device"}),
    },
}
RUNNER_SCHEDULER_OPTIONS.update(
    {pid: entry["scheduler_options"] for pid, entry in PREREG_RUNS.items()})


def prereg_due(
    receipts: Iterable[tuple[str, str]],
    registry: Mapping[str, Mapping] | None = None,
) -> list[str]:
    """The pre-registered runs whose graded receipt has not landed.

    ``receipts`` are ``(generated_at, experiment)`` pairs read from COMMITTED
    receipts, so two boxes reading the same ledger agree. An entry is due
    until some receipt carries its ``experiment`` tag with a stamp strictly
    after its ``registered_at``.

    When it cannot see, it says due: an unparseable stamp is not counted as
    the graded run. Running when unsure costs one run (and the prereg already
    says a later run never replaces the graded one); retiring when unsure
    would silently drop the measurement the prereg exists for.
    """
    reg = PREREG_RUNS if registry is None else registry
    pairs = [(str(s), str(e)) for s, e in receipts if s and e]
    due: list[str] = []
    for pid, entry in reg.items():
        anchor = _parse_stamp(str(entry.get("registered_at", "")))
        if anchor is None:
            due.append(pid)
            continue
        landed = False
        for stamp, experiment in pairs:
            if experiment != entry.get("experiment"):
                continue
            dt = _parse_stamp(stamp)
            if dt is not None and dt > anchor:
                landed = True
                break
        if not landed:
            due.append(pid)
    return due


def runner_for(milestone_id: str) -> str | None:
    """Return the runnable ``lab`` subcommand for a milestone, if one exists."""

    return RUNNERS.get(milestone_id)


# ── the portfolio rotation ──────────────────────────────────────────────────
# Curated and committed — NOT derived from RUNNERS. Membership is a cost
# decision as much as a capability one, so changes are deliberate one-line PRs.
# Deliberately excluded at birth:
#   M12 — the full parallel-tempering run exceeds the Windows PT2H task slot
#         (ExecutionTimeLimit in the nightly task XML); the `--quick` variant
#         ships a `[~]` null every pass (all three committed M12 receipts are
#         quick-run nulls). Either membership choice is receipt spam.
#   M16 — same wall-clock class as M12 (3D spin-glass aging).
#   K02 — an N-ladder, not a single run: five population sizes × five initial
#         conditions is ~20 min of CPU, the same wall-clock class as M12/M16, and
#         its verdict is a once-measured N-scaling statement rather than a nightly
#         pulse. Hand-run, like M12/M16.
# M01 stays as ONE slot: the calibration pulse, demoted from daily headline.
# K01 joined 2026-08-02 with the K (coherence) track: ~105 s of NumPy on CPU, no
# hardware gate, and a self-contained calibration whose verdict is meaningful on
# every pass — it clears both bars the exclusions above were written to enforce.
# It sits with the physics rungs rather than at the tail, because the walk is
# grouped: the convergence ladders (M, K) first, then the citizen-science tracks
# (C, A, I). That keeps I01 — the one gated slot — last, where the wrap lands on
# the M01 calibration pulse.
# A03 joined 2026-08-07 beside A01 on the astronomy track: ~445 s of NumPy on
# CPU after a one-time 328 MB GWOSC fetch that then lives in ~/.lab/cache, so
# steady-state cost is the same class as C01/A01. It ships a `[~]` null, which
# would normally read as receipt spam (see the M12 exclusion above) — the
# difference is that A03's null is CONTROLLED: every pass re-proves the filter
# recovers an injected chirp mass to ~2e-5 Msun before reporting on the sky, so
# a passing receipt is a live statement that the pipeline still works, and the
# day the sky column changes it will be because something real changed.
# 2026-08-14 growth (the planner era): M18, K02 and A04 joined once the value
# function took over selection — the original curation existed partly to stop
# a dumb wheel from wasting turns, and the planner's class ordering + repeat
# decay now do that by law, so membership is bounded by SAFETY, not taste.
# M18 = 227 s full GPU run; A04 ≈ 130 s warm with deadline-guarded MAST calls
# (a network outage fails one slot, never wedges it); K02's hero ladder is
# ~63 min — inside the Windows task ExecutionTimeLimit, and its cost divisor
# makes the planner reach for it rarely, which is the correct cadence for a
# verified rung. M12/M16 REMAIN excluded by wall-clock class (PT2H-exceeding
# full runs / null-spam quick variants — see the 2026-08-01 rotation doc);
# they are still hand-run.
# K03 joined 2026-08-15 with its runner: ~45-60 min of NumPy CPU — the same
# wall-clock class as K02's hero ladder, which the planner's cost divisor
# already prices correctly. Its verdict is a live literature adjudication
# (Daido vs Hong), so a rare re-measure is meaningful, not receipt spam.
# K04, C05 and P01 joined 2026-08-30. Their runners had been merged and
# registered — K04 on 08-22 (#126), C05 on 08-22 (#123) — and then never given a
# rotation slot, so they were structurally unpickable and had produced ZERO
# reports each. Admission is by SAFETY, so each was timed once out-of-rotation
# against an isolated LAB_HOME before being added, not admitted on taste:
#   K04   11.1 s  almost-sure synchronization reproduced
#   A07   24.4 s  Kepler III + Laplace resonance from live JPL Horizons
#   C05   58.8 s  24/24 windows byte-identical, deep window calibrated
#   A02  126.5 s  variable-star light curve + period — A04's MAST class
#   P01  145.5 s  HP lattice fold (the one committed receipt said ~133 s)
# All five are inside M18's 227 s class, well under K02's ~63 min hero ladder.
# None was admitted on taste; each ran once against an isolated LAB_HOME first.
ROTATION: tuple[str, ...] = (
    "M01", "M02", "M03", "M04", "M05", "M06", "M07", "M08", "M09", "M10",
    "M11", "M13", "M14", "M15", "M17", "M18", "K01", "K02", "K03", "C01",
    "A01", "A03", "A04", "K04", "A07", "C05", "A02", "P01", "I01",
)
# NOTE: I01 stays LAST. It is the hardware-gated member, and three tests in
# tests/test_next.py exercise skip-and-wrap through that final position
# (they assert ROTATION[-1] == "I01" explicitly). New members go BEFORE it.
# Appending after I01 reds those three; that is the suite doing its job.

# Every registered runner that is NOT in ROTATION, with the reason. This exists
# because the omission above was invisible: the new-milestone checklist covers
# RUNNERS, cli, the checks registry, MILESTONES, the pot splice and the web
# GARDEN_SPECS count — and not ROTATION. So a runner could be built, tested,
# merged and pass CI while remaining permanently uncallable. Three did.
# `test_rotation_covers_every_runner` now fails if a runner appears in neither
# map, which makes the omission impossible rather than merely fixed.
ROTATION_EXCLUDED: dict[str, str] = {
    "A05": "the frontier branch owns the open bench — rotation must never "
           "double-dispatch it (it has its own windowsill-hunt.timer)",
    "C03": "the frontier branch owns the open bench — C03 is an OPEN "
           "milestone and the planner dispatches it by class, so a rotation "
           "slot would double-dispatch it exactly as it would A05",
    "M12": "wall-clock class — PT2H-exceeding full run; hand-run, see the "
           "2026-08-01 rotation doc",
    "M16": "wall-clock class — null-spam quick variant; hand-run, same doc",
}


def _i01_hardware_gate() -> str | None:
    """I01 needs a real dark-frame stack the DISPATCH can actually measure.

    Deterministic and disclosed: the scheduler checks configuration only — it
    never probes a device. Eligible exactly when ``WINDOWSILL_I01_FRAMES``
    names an existing stack, because that is the one input a scheduled bare
    ``lab i01`` reads (the dispatch passes no capture flags, and ``run_i01``
    never consults ``LAB_I01_CAMERA``). A camera-only config must NOT pass:
    the dispatched run would exit 3 with no receipt, the pointer would never
    advance, and every later pass would re-pick I01 — a rotation livelock.
    Live capture stays an attended ``lab i01 --camera N``.
    """
    frames = os.environ.get("WINDOWSILL_I01_FRAMES")
    if frames and Path(frames).exists():
        return None
    if os.environ.get("LAB_I01_CAMERA"):
        return (
            "no-frames: LAB_I01_CAMERA is set, but a scheduled bare `lab i01` "
            "cannot capture (live capture is an attended `lab i01 --camera N`);"
            " set WINDOWSILL_I01_FRAMES to an existing dark-frame stack to put "
            "I01 in rotation"
        )
    return (
        "no-camera: no capture device configured (LAB_I01_CAMERA unset) and "
        "WINDOWSILL_I01_FRAMES names no existing dark-frame stack"
    )


def hunt_lane_assigned() -> tuple[int, ...] | None:
    """The sectors this box is ASSIGNED, before subtracting the used-up ones.

    Callers almost always want ``hunt_lane``. This one exists so the A05 gate
    can tell "you were never given a lane" apart from "you were given one and
    have finished it" — two very different things to print at 3 a.m.

    The A05 sector split (2026-08-14 handoff: win = 2,29 · loam = 3,30) is
    box-local configuration, exactly like I01's frame stack: the env var
    ``WINDOWSILL_HUNT_SECTORS`` wins, else the ``LAB_HOME/hunt-sectors`` file
    (one line, comma-separated sector ints — friendlier to a Windows
    Scheduled Task than env plumbing). Malformed config reads as unassigned:
    a box that cannot prove its lane must not hunt — on 2026-08-15 a bare
    hunt on the wrong box's lane silently overwrote a committed receipt and
    took a lead-awaiting-human-review row with it.
    """
    raw = os.environ.get("WINDOWSILL_HUNT_SECTORS", "")
    if not raw:
        from .labhome import LAB_HOME   # lazy: keep module import stdlib-only
        path = LAB_HOME / "hunt-sectors"
        try:
            raw = path.read_text(encoding="utf-8").strip() if path.exists() else ""
        except OSError:
            raw = ""
    if not raw:
        return None
    try:
        sectors = tuple(int(part) for part in raw.replace(",", " ").split())
    except ValueError:
        return None
    return sectors or None


def hunt_lane() -> tuple[int, ...] | None:
    """This box's HUNTABLE survey sectors, or ``None`` when it has none left.

    Assignment minus exhaustion. A sector whose enumerable window is consumed
    is not part of this box's lane any more, and subtracting it HERE rather
    than at the dispatch site is deliberate: ``_hunt_status_for_dispatch``
    picks with ``max()`` over committed coverage, and every other caller that
    asks "what may this box hunt" would otherwise have to remember to subtract
    for itself. One concept, one place, and a stubbed ``hunt_lane`` in a test
    stays hermetic instead of reaching for the developer's real ``~/.lab``.
    """
    assigned = hunt_lane_assigned()
    if assigned is None:
        return None
    used_up = exhausted_sectors()
    live = tuple(s for s in assigned if s not in used_up)
    return live or None


def exhausted_sectors() -> frozenset[int]:
    """Lane sectors whose enumerable window is consumed, per this box's record.

    ``a04.sector_targets`` enumerates a ``max_pages x pagesize`` WINDOW, not a
    sector; once a lane has drunk that window dry every slice it can still draw
    is a handful of targets, ``check_a05`` returns None on all of them, and the
    receipt is withheld. Withheld means UNCOMMITTED — which is precisely why
    dispatch could not see it. ``cli._hunt_status`` measures remaining coverage
    as ``n_enumerated - searched`` over COMMITTED receipts, so a sector failing
    this way never advances its own counter, keeps the largest remaining count
    in the lane, and is re-picked by ``max()`` on the next slot. Forever.

    That livelock is not hypothetical and it is not new. The exhaustion branch
    in ``scripts/a05_hunt.py`` was written on 2026-08-26 for loam's sector 3,
    which burned 11 consecutive slots while the morning pulse — reading
    pot.json's mtime rather than unit state — called the lane green throughout.
    It stopped the wasted grade RETRIES. It did not tell dispatch, so windows
    entered the identical loop on sector 2 the same week and stayed in it for
    112 slots: every six hours, a real search of an unsearchable window, an
    ungraded receipt, and exit 0.

    So the run that discovers exhaustion records it here, and dispatch reads it.
    One line per sector in ``LAB_HOME/hunt-exhausted``, box-local like
    ``hunt-sectors`` beside it, because "which of my sectors are used up" is a
    fact about this box's own history and not about the public record. Blank
    lines and ``#`` comments are ignored so a human can annotate why. Malformed
    content reads as EMPTY rather than as "everything is exhausted": the failure
    that silently stops a box from hunting is worse than the one that lets it
    try a sector twice, and trying twice is merely wasteful while not hunting at
    all is invisible.
    """
    from .labhome import LAB_HOME       # lazy: keep module import stdlib-only
    path = LAB_HOME / "hunt-exhausted"
    try:
        raw = path.read_text(encoding="utf-8") if path.exists() else ""
    except OSError:
        return frozenset()
    out: set[int] = set()
    for line in raw.splitlines():
        line = line.split("#", 1)[0].strip()
        if not line:
            continue
        try:
            out.add(int(line))
        except ValueError:
            continue                    # one bad line is not a dead lane
    return frozenset(out)


def _a05_survey_gate() -> str | None:
    """A05 dispatches only on a box with an assigned lane that still has sky.

    Same contract as the I01 gate: deterministic, configuration + committed
    files only, never probes hardware or network. Refusing here keeps the
    scheduler honest instead of livelocked — a dispatched hunt with no lane
    or no remaining coverage would exit without a receipt and be re-picked
    forever.
    """
    lane = hunt_lane()
    if lane is None:
        # Assigned a lane and finished it is a DIFFERENT problem from never
        # having been given one, and it takes a different fix: this box needs
        # new sky, not configuration. Printing "no assigned survey sectors" at
        # a box that has two would send the reader to a file that is already
        # correct — the same wrong-pointer that cost 112 slots.
        #
        # Proven, not inferred from ``lane is None``: a caller that has
        # deliberately stubbed the lane away means "unassigned", and this must
        # not talk over it by re-reading the config behind its back. Distinct
        # from the ``lane-exhausted`` below, which is about committed coverage
        # counters rather than a consumed enumeration window.
        assigned = hunt_lane_assigned()
        used_up = exhausted_sectors()
        if assigned and used_up and all(s in used_up for s in assigned):
            return (
                "lane-consumed: every assigned sector "
                f"({', '.join(str(s) for s in assigned)}) has had its "
                "enumerable window consumed — assign a sector with headroom "
                "in LAB_HOME/hunt-sectors, or drop a line from "
                "LAB_HOME/hunt-exhausted to search one again"
            )
        return (
            "no-lane: this box has no assigned survey sectors — set "
            "WINDOWSILL_HUNT_SECTORS or write LAB_HOME/hunt-sectors "
            "(2026-08-14 split: win '2,29' · loam '3,30') to put A05 in "
            "dispatch"
        )
    from . import cli   # lazy: cli imports this module at load time
    status = cli._hunt_status()
    if status is None:
        return "no-sky: committed receipts show no remaining enumerated coverage"
    per_sector = status.get("per_sector") or {}
    remaining = sum(per_sector.get(sector, 0) for sector in lane)
    if remaining <= 0:
        return (f"lane-exhausted: sectors {','.join(map(str, lane))} have no "
                "remaining committed coverage (other lanes may still have sky)")
    return None


# milestone id → gate; a gate returns None (eligible) or a named skip reason.
HARDWARE_GATES: dict[str, Callable[[], str | None]] = {
    "I01": _i01_hardware_gate,
    "A05": _a05_survey_gate,
}


#: Milestones this box's campaign scheduler must NOT claim, because another
#: lane on the same box already runs them on its own schedule. Comma-separated
#: ids in ``LAB_NEXT_SKIP``; unset means claim everything, which is the old
#: behaviour and stays the default.
#:
#: The case this exists for (2026-08-21): loam runs A05 twice over. The
#: dedicated ``windowsill-hunt.timer`` hunts its sectors with a 100-minute
#: budget and lands a receipt every slot, while the campaign ALSO picked A05 as
#: the open frontier four times a day and ran it with the scheduler's slot-safe
#: 45-minute default — which, after the 2026-08-20 search level-ups made each
#: target dearer, stopped being enough to finish a slice. Passes 134-137 each
#: burnt ~45 minutes, wrote no receipt ("no receipt is written for an incomplete
#: slice"), published nothing, and left the physics ladder untouched because A05
#: absorbed every turn. Green unit, exit 0, 26 hours of no progress.
#:
#: Declaring the lane is the fix, not tuning the budget: two lanes hunting the
#: same sectors was duplicated work even when it succeeded.
def lane_owner_reason(milestone_id: str) -> str | None:
    """None unless another lane on this box owns ``milestone_id``."""
    raw = os.environ.get("LAB_NEXT_SKIP", "")
    owned = {part.strip().upper() for part in raw.split(",") if part.strip()}
    if milestone_id.upper() not in owned:
        return None
    return (f"owned-elsewhere: another lane on this box runs {milestone_id} on "
            "its own schedule (LAB_NEXT_SKIP) — this scheduler advances the rest")


def hardware_gate_reason(milestone_id: str) -> str | None:
    """None when the milestone may be dispatched here, else a named reason.

    Two kinds of refusal, both deterministic and both disclosed by the caller:
    lane ownership (another scheduler on this box owns it) and the milestone's
    own hardware gate. Ownership is checked first — if we are not the lane that
    runs it, whether our hardware could is not the question.
    """
    owner = lane_owner_reason(milestone_id)
    if owner is not None:
        return owner
    gate = HARDWARE_GATES.get(milestone_id)
    return gate() if gate is not None else None


def select_rotation(
    milestones: list[dict], last_mid: str | None,
) -> tuple[str | None, list[tuple[str, str]]]:
    """Pick the next eligible ROTATION slot after ``last_mid`` (wrapping).

    Pure selection: reads state, runs nothing, edits nothing. Returns
    ``(pick, skips)`` where ``skips`` is every ``(milestone, reason)`` walked
    over — the caller must disclose them (a log line, not a receipt).
    Eligibility: a registered runner, a passing hardware gate, and not
    currently OPEN (the frontier branch owns the open bench — rotation must
    never double-dispatch it). An unknown or absent pointer starts at slot 0.
    Nothing eligible → ``(None, skips)`` and the caller fails closed to the
    heartbeat with a named reason.
    """
    skips: list[tuple[str, str]] = []
    if not ROTATION:
        return None, skips
    open_ids = {m.get("id") for m in milestones if m.get("status") == "open"}
    start = (ROTATION.index(last_mid) + 1) % len(ROTATION) if last_mid in ROTATION else 0
    for offset in range(len(ROTATION)):
        mid = ROTATION[(start + offset) % len(ROTATION)]
        if mid not in RUNNERS:
            skips.append((mid, "no runner registered"))
            continue
        reason = hardware_gate_reason(mid)
        if reason is not None:
            skips.append((mid, reason))
            continue
        if mid in open_ids:
            skips.append((mid, "open on the bench — the frontier branch owns it"))
            continue
        return mid, skips
    return None, skips


def _newest_milestone(
    records: Iterable[tuple[str, str]], *, only_rotation: bool,
) -> str | None:
    """Max-stamp milestone over ``records``, optionally rotation-members only.

    Max is by stamp string (ISO stamps and bare ``YYYY-MM-DD`` dates share a
    lexicographic order; a bare date sorts before any stamped receipt of the
    same day), tie-broken by milestone id so every box derives the identical
    answer from the same committed ledger regardless of iteration order.
    """
    best: tuple[str, str] | None = None
    for stamp, mid in records:
        if not stamp or not mid:
            continue
        mid = str(mid)
        if only_rotation and mid not in ROTATION:
            continue
        key = (str(stamp), mid)
        if best is None or key > best:
            best = key
    return best[1] if best else None


def rotation_pointer(records: Iterable[tuple[str, str]]) -> str | None:
    """The newest-stamped receipt THE ROTATION OWNS — the committed pointer.

    ``records`` are ``(generated_at_or_date, milestone)`` tuples read from the
    committed receipts ledger (``reports/receipts/``), the same clone-stable
    derivation ``publish.run_cadence`` trusts.

    Receipts for milestones OUTSIDE ``ROTATION`` are skipped rather than
    returned as an unknown pointer. They exist and they are not rare: M12/M16
    are excluded from the rotation by name but are still hand-run (four such
    receipts are already committed), and the frontier lands one the moment its
    milestone gets a runner. An unknown pointer restarts the walk at slot 0, so
    letting one win meant a single manual ``lab m12`` re-seeded M01 as the next
    pick and rewound the whole lap — reintroducing exactly the M01-every-pass
    bias the rotation exists to remove. Skipping them resumes from the last
    slot the rotation itself ran.

    No rotation receipt → ``None`` → the walk opens at the first slot. Callers
    disclosing that case should use ``newest_receipt_milestone`` to say WHY
    (empty ledger vs. a ledger with only out-of-rotation receipts).
    """
    return _newest_milestone(records, only_rotation=True)


def newest_receipt_milestone(records: Iterable[tuple[str, str]]) -> str | None:
    """Newest-stamped receipt of ANY milestone — disclosure only, never selection.

    Selection reads ``rotation_pointer``. This exists so a reason line can name
    the out-of-rotation receipt that is NOT being used as the pointer, instead
    of claiming an empty ledger.
    """
    return _newest_milestone(records, only_rotation=False)


# ── the value-function planner (v1) ─────────────────────────────────────────
# WHY THIS EXISTS: 84 of the first 136 committed receipts were M01 (x40) and
# M02 (x44). Two scheduler bugs — a stuck open-pointer falling back to M01
# nightly, and a stem-slice parse bug livelocking M01→M02-every-pass for nine
# days — made the lab re-run verified calibration rungs on loop while CI
# stayed green. The round-robin walk (`select_rotation`) fixed the pointer but
# still treats a never-measured rung and a canary that ran yesterday as equal
# citizens. The planner replaces "whose turn is it" with "what is a turn worth":
# every decision is a value/cost score derived from the receipts ledger itself,
# the decision ships inside the receipt it produces, and repeats decay by law
# so no defect in any OTHER part of the scheduler can ever again buy 40
# consecutive receipts of one slug.

#: Planner identity stamped into every decision record — bump on any scoring
#: change so an old receipt's planned block is never re-derived against new law.
#:
#: v2 (2026-09-09): staleness capped at due instead of 4x, and canary value
#: divided by the samples already taken. v1 planned honestly under a law that
#: paid for replay; its receipts are not regraded (check_planned_decision's
#: PLANNER_VERSION boundary passes them vacuously) because they were not wrong
#: under the law they were planned by — the LAW was wrong.
#:
#: v4 (2026-11-30): two changes. (1) null-retry SATURATES like a canary:
#: value / (1 + prior receipts). Under v2 a null kept a flat 3.0 forever and
#: outranked every canary (ceiling 0.5), so whenever the repeat cap benched
#: the frontier the same null took the turn: 11/22-11/30 ran C03,C03,C03,A03
#: on loop, 7 A03 receipts in 7 days with one identical headline, and every
#: other rung starved. (2) a `prereg-due` class (PREREG_RUNS above) so a
#: pre-registered run is reachable from the scheduler at all. "v3" is skipped
#: on purpose: open PR #188 claims it for the rerun gate, and two different
#: laws must never share one version string.
#:
#: v5 (2026-11-30): v4 plus the rerun gate (PR #188, drafted as "v3" on
#: 2026-11-04 and never shipped under that string). A candidate whose next run
#: would repeat its newest receipt exactly (same code closure, Python and
#: libraries; see ``lab.rerun_gate``) is not a candidate at all: it leaves the
#: board as a named skip. Scoring is v4's, so every v4 ceiling still holds; v5
#: only removes entries. A pre-registered run is never gated: the prereg is the
#: new question, and it has no graded receipt to compare against. The repeat
#: decay could not do this: it is per CONSECUTIVE run and resets when anything
#: else runs, so C03/C03/C03/A03/C03… repeated two identical results for days
#: without ever tripping it.
PLANNER_VERSION = "v5"

#: Class base values, strictly ordered: an OPEN frontier milestone is the whole
#: point of the lab; a rung that has NEVER produced a receipt is a missing
#: measurement; a NULL is a kept miss worth an occasional retry; a VERIFIED
#: rung is a canary — near-worthless the day after it ran, due again in a week.
OPEN_FRONTIER_VALUE = 8.0
NEVER_RUN_VALUE = 5.0
NULL_RETRY_VALUE = 3.0
VERIFIED_CANARY_VALUE = 1.0
#: A pre-registered graded run that has not happened is frontier work: the
#: prediction is on the books and only the measurement is missing.
PREREG_DUE_VALUE = OPEN_FRONTIER_VALUE

#: When EVERY candidate on the board is a canary — a re-run of something already
#: green — the planner is not advancing anything and should say so rather than
#: pick the stalest one and look busy. Measured 2026-08-24: twelve consecutive
#: passes were canaries, and in 160 passes of history a canary has changed
#: exactly ZERO verdicts. The re-runs are not worthless, but a lane that can only
#: do maintenance is a fact the operator needs, not a state to hide.
#:
#: This is the same refusal the deep lane makes with an empty queue: an idle lane
#: reports the vacuum, it does not manufacture work. See
#: docs/design/2026-08-24-deployment-note.md §4.2 for the outage that taught it.
ALL_CANARY_REASON = ("every eligible candidate is a re-run of an already-verified "
                     "milestone — the frontier has nothing runnable")

#: A verified canary comes due over about a week: its staleness multiplier is
#: log2(1 + days/CANARY_HALF_LIFE_DAYS) — ~0.19 the day after it ran, 1.0 at
#: seven days, then slow growth.
CANARY_HALF_LIFE_DAYS = 7.0

#: Staleness cap. A canary comes DUE at one half-life and never appreciates
#: past due: 1.0, not 4.0.
#:
#: Lowered 2026-09-09. At 4.0 this was a replay incentive with a value function
#: bolted to it — the longer a verified rung sat, the MORE the planner wanted
#: it, so the board refilled itself forever and M01 accumulated 45 receipts
#: carrying one identical headline. It also broke the class order the docstring
#: above claims: a canary at 4.0 outranks a NULL_RETRY at 3.0, so a kept miss
#: worth retrying lost to a rung that had already answered.
#:
#: "Due" is the whole honest claim for a regression canary. Being ignored for a
#: further month does not make Onsager's constant more in need of remeasuring.
STALENESS_CAP = 1.0

#: Repeat SATURATION — the marginal information in one more identical sample.
#:
#: A verified canary's value is divided by (1 + prior receipts for that mid), so
#: the 46th M01 run is worth 1/46th of the first. This is the term that actually
#: breaks a carousel, and it exists because decay alone provably cannot: the
#: consecutive-repeat decay below is SYMMETRIC across a uniform rotation — every
#: mid pays it equally, nothing reorders, and a round-robin is a fixed point of
#: any symmetric value function. That is why the 2026-08-14 planner diversified
#: the replay (110 receipts over 27 milestones, 5-7 each) without changing what
#: the lab published. Saturation is ASYMMETRIC: it prices measurements already
#: taken, so a rung answered 45 times falls below one answered twice.
#:
#: Canaries only. A never-run rung has no samples, a null-retry is a kept miss,
#: and the hunt searches fresh sky every turn (exempt, like the decay).
#: Applied in :func:`plan_turn` as ``value /= 1 + prior_runs[mid]``.

#: The repeat law's hard cap: with at least two eligible candidates of nonzero
#: base value, the planner cannot choose the same mid more than this many
#: consecutive times. The exponential decay (value × 2^-repeats) makes a
#: fourth repeat unlikely; the cap makes it impossible — decay alone cannot
#: bound a frontier rung whose base value dwarfs every alternative.
REPEAT_HARD_CAP = 3

#: The synthetic survey-hunt candidate (scripts/a05_hunt.py). Not a ROTATION
#: member and not in RUNNERS — callers that cannot dispatch it pass
#: ``hunt_status=None`` and it never appears.
HUNT_CANDIDATE = "A05-HUNT"

#: The milestone the hunt candidate belongs to — ownership is asked of A05
#: itself, never of the synthetic candidate id.
A05_MILESTONE = "A05"

#: remaining_targets at (or above) which the hunt scores full OPEN_FRONTIER
#: value; below it the hunt's value scales down linearly with what is left.
HUNT_FULL_VALUE_TARGETS = 500


def _parse_stamp(stamp: str) -> datetime | None:
    """A receipt stamp (ISO datetime or bare ``YYYY-MM-DD``) as aware UTC.

    Unparseable stamps return ``None`` — the caller degrades, never raises,
    because a malformed committed receipt must not kill the scheduler.
    """
    try:
        parsed = datetime.fromisoformat(str(stamp).replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def _head_run(ordered: list[tuple[str, str]]) -> tuple[str | None, int]:
    """The mid at the head (newest stamp) of the ledger and its consecutive run.

    Counted over ALL receipts, rotation members or not: a manual ``lab m12``
    genuinely breaks an M01 streak, so it genuinely resets the decay.
    """
    if not ordered:
        return None, 0
    head = ordered[-1][1]
    run = 0
    for _stamp, mid in reversed(ordered):
        if mid != head:
            break
        run += 1
    return head, run


def plan_turn(
    records: Iterable[tuple[str, str]],
    milestones: Mapping[str, str] | None = None,
    now: datetime | None = None,
    hunt_status: Mapping[str, object] | None = None,
    durations: Mapping[str, Sequence[float]] | None = None,
    prereg_due: Iterable[str] | None = None,
    unchanged: Mapping[str, str] | None = None,
) -> tuple[str | None, dict]:
    """Score every eligible candidate and pick the most valuable turn.

    v4: ``prereg_due`` names PREREG_RUNS ids whose graded receipt has not
    landed (``curriculum.prereg_due`` over the committed receipts). Each rides
    in as a ``prereg-due`` candidate at PREREG_DUE_VALUE, behind its
    milestone's lane/hardware gate, and wins exact ties. A null-retry now
    saturates like a canary (value / (1 + prior receipts)).

    Pure in the scheduler's sense: reads committed state (``records`` — the
    ``(stamp, mid)`` receipt-ledger tuples ``cli._receipt_records`` produces —
    plus a ``{mid: status}`` mapping the caller derives from
    ``parse_milestones``), runs nothing, writes nothing. Every input the score
    depends on is a parameter, so a checker holding the same ledger re-derives
    the same decision (``now`` defaults to the wall clock; pass it explicitly
    to re-derive). The hardware gates it consults read configuration only, the
    same promise ``select_rotation`` makes.

    Candidates: ROTATION members with a runner and a passing hardware gate;
    plus any OPEN milestone with a runner and passing gate (the frontier —
    inside or outside the rotation, its class outscores everything, which is
    the 2026-06-26 frontier-first decision expressed as value instead of
    branch order); plus the synthetic ``A05-HUNT`` when ``hunt_status`` says
    targets remain.

    Score(mid) = value(mid) / cost(mid):

    * class base value (constants above), staleness-scaled for verified rungs;
    * repeat decay — value × 2^-(consecutive repeats at the ledger head), and
      at ``REPEAT_HARD_CAP`` repeats the value drops to zero outright whenever
      any other candidate still scores above zero. The hunt is EXEMPT: each
      hunt turn searches a fresh slice of the sector (cumulative by
      construction), so a repeated hunt is new coverage, not a re-measurement;
    * cost — ``max(1.0, median_wall_seconds / median_of_medians)`` when the
      caller supplies durations, else 1.0. A penalty only, never a discount:
      clamping at 1.0 keeps a cheap canary from buying its way past the class
      ordering, so the invariant above survives the cost seam.

    ``unchanged`` (planner v5) maps mid → reason for every mid whose next run
    would only repeat its newest receipt (``rerun_gate.unchanged_since_last_run``
    computes it; the caller passes it in so this function stays pure). Such a
    mid is never scored: it is disclosed in ``skips`` with its reason. The hunt
    is exempt here exactly as it is from the repeat decay.

    Ties break by the rotation walk order starting after the ledger pointer —
    the planner degrades EXACTLY to ``select_rotation`` when the scores cannot
    distinguish candidates, which keeps two boxes reading the same committed
    ledger picking different slots, not the same one.

    Returns ``(mid, decision)`` — ``mid`` is ``None`` only when nothing is
    eligible. ``decision`` is the receipt-ready record: chosen, one-line
    reason, top-5 scoreboard, planner version, and the named skips the caller
    must disclose.
    """
    statuses = dict(milestones or {})
    unchanged = dict(unchanged or {})
    if now is None:
        now = datetime.now(timezone.utc)
    ordered = sorted(
        (str(stamp), str(mid)) for stamp, mid in records if stamp and mid
    )
    head_mid, head_run = _head_run(ordered)
    last_stamp: dict[str, str] = {}
    #: Receipts already on the ledger per mid — the denominator of the
    #: saturation term. Counted over the WHOLE committed ledger, not a window:
    #: the question saturation asks is "how many times has this already been
    #: answered", and a sample taken in June still counts as taken.
    prior_runs: dict[str, int] = {}
    for stamp, mid in ordered:
        last_stamp[mid] = stamp  # ordered ascending — the last write wins
        prior_runs[mid] = prior_runs.get(mid, 0) + 1

    skips: list[tuple[str, str]] = []
    open_ids = [m for m, s in statuses.items() if s == "open"]

    # Ordered candidate list; rank is the tie-break (see docstring).
    pointer = _newest_milestone(ordered, only_rotation=True)
    start = (ROTATION.index(pointer) + 1) % len(ROTATION) \
        if pointer in ROTATION else 0
    candidates: list[tuple[str, int]] = []   # (mid, walk_rank)
    for mid in open_ids:
        if mid in ROTATION:
            continue  # ranked below with its rotation slot; class still wins
        if mid not in RUNNERS:
            continue  # branch-1 territory: cli names "no runner" itself
        reason = hardware_gate_reason(mid) or unchanged.get(mid)
        if reason is not None:
            skips.append((mid, reason))
            continue
        candidates.append((mid, -2))         # exact ties: the bench wins
    for pid in dict.fromkeys(prereg_due or ()):
        entry = PREREG_RUNS.get(pid)
        if entry is None:
            skips.append((pid, "not a registered pre-registered run"))
            continue
        # Never ``unchanged``: the rerun gate compares a run with its own
        # newest receipt, and a due prereg has no graded receipt yet. Its
        # milestone's old receipts answer a different question.
        reason = hardware_gate_reason(entry["milestone"])
        if reason is not None:
            skips.append((pid, reason))
            continue
        candidates.append((pid, -3))         # a prereg'd run wins exact ties
    if hunt_status is not None and int(hunt_status.get("remaining_targets", 0) or 0) > 0:
        # The hunt rides in as its own candidate rather than as A05's rotation
        # slot, so it has to consult A05's ownership itself — the frontier
        # branch refusing A05 upstream does not reach this list. Missing that
        # is how the 2026-08-21 fix first failed its own dry run: the scheduler
        # skipped A05 as owned-elsewhere and the planner immediately re-picked
        # it here, one layer down.
        hunt_owner = lane_owner_reason(A05_MILESTONE)
        if hunt_owner is not None:
            skips.append((HUNT_CANDIDATE, hunt_owner))
        else:
            candidates.append((HUNT_CANDIDATE, -1))
    for offset in range(len(ROTATION)):
        mid = ROTATION[(start + offset) % len(ROTATION)]
        if mid not in RUNNERS:
            skips.append((mid, "no runner registered"))
            continue
        reason = hardware_gate_reason(mid) or unchanged.get(mid)
        if reason is not None:
            skips.append((mid, reason))
            continue
        candidates.append((mid, offset))

    med_by_mid: dict[str, float] = {}
    if durations:
        for mid, walls in durations.items():
            walls = [w for w in walls if isinstance(w, (int, float)) and w > 0]
            if walls:
                med_by_mid[mid] = statistics.median(walls)
    norm = statistics.median(med_by_mid.values()) if med_by_mid else 1.0

    scoreboard: list[dict] = []
    for mid, rank in candidates:
        if mid == HUNT_CANDIDATE:
            cls = "hunt"
            remaining = int(hunt_status.get("remaining_targets", 0) or 0)
            value = OPEN_FRONTIER_VALUE * min(
                1.0, remaining / HUNT_FULL_VALUE_TARGETS)
        elif mid in PREREG_RUNS:
            cls, value = "prereg-due", PREREG_DUE_VALUE
        elif statuses.get(mid) == "open":
            cls, value = "open-frontier", OPEN_FRONTIER_VALUE
        elif mid not in last_stamp:
            cls, value = "never-run", NEVER_RUN_VALUE
        elif statuses.get(mid) == "null":
            # v4 saturation: a kept miss is worth an OCCASIONAL retry, not
            # every turn the frontier is benched. Same asymmetric term as the
            # canary: the 31st identical A03 null is worth 1/31 of the first.
            cls = "null-retry"
            value = NULL_RETRY_VALUE / (1.0 + prior_runs[mid])
        else:
            cls = "verified-canary"
            stamped = _parse_stamp(last_stamp[mid])
            if stamped is None:
                multiplier = 1.0  # unreadable stamp: neither free nor urgent
            else:
                days = max(0.0, (now - stamped).total_seconds() / 86400.0)
                multiplier = min(
                    STALENESS_CAP,
                    math.log2(1.0 + days / CANARY_HALF_LIFE_DAYS),
                )
            # Saturation (see CANARY_SATURATION): the marginal information in
            # one more identical sample. Asymmetric by construction — this is
            # the term a uniform carousel cannot survive, because it prices
            # samples ALREADY TAKEN rather than time elapsed.
            value = VERIFIED_CANARY_VALUE * multiplier / (1.0 + prior_runs[mid])
        repeats = head_run if (mid == head_mid and mid != HUNT_CANDIDATE) else 0
        value *= 2.0 ** -repeats
        cost = max(1.0, med_by_mid[mid] / norm) if mid in med_by_mid and norm > 0 \
            else 1.0
        scoreboard.append({
            "mid": mid, "cls": cls, "value": round(value, 4),
            "cost": round(cost, 4), "score": round(value / cost, 4),
            "repeats": repeats, "prior_runs": prior_runs.get(mid, 0),
            "_rank": rank,
        })

    # The repeat law's hard cap: decay alone cannot bound a class gap.
    capped = next(
        (e for e in scoreboard if e["repeats"] >= REPEAT_HARD_CAP), None)
    if capped is not None and any(
            e["score"] > 0 for e in scoreboard if e is not capped):
        capped["value"] = 0.0
        capped["score"] = 0.0
        capped["cls"] += " (repeat-capped)"

    scoreboard.sort(key=lambda e: (-e["score"], e["_rank"], e["mid"]))
    decision: dict = {"planner": PLANNER_VERSION, "skips": skips}
    if not scoreboard:
        decision.update({
            "chosen": None, "scoreboard": [],
            "reason": f"planner {PLANNER_VERSION}: no eligible candidates",
        })
        return None, decision

    top, runner_up = scoreboard[0], (scoreboard[1] if len(scoreboard) > 1 else None)
    chosen = top["mid"]
    if runner_up is not None and runner_up["score"] == top["score"]:
        # A tie is the round-robin case — say so in the rotation's own words.
        if not ordered:
            context = "no receipts — rotation opens at its first slot"
        elif pointer is None:
            newest = _newest_milestone(ordered, only_rotation=False)
            context = (
                f"no rotation receipt yet (newest is {newest}, outside the "
                "rotation) — rotation opens at its first slot"
            )
        else:
            context = (
                f"rotation continues after {pointer} "
                f"(tie at {top['score']:.2f})"
            )
        reason = f"planner {PLANNER_VERSION}: {chosen} {top['cls']} — {context}"
    elif runner_up is None:
        reason = (
            f"planner {PLANNER_VERSION}: {chosen} {top['cls']} "
            f"(score {top['score']:.2f}) is the only eligible candidate"
        )
    else:
        reason = (
            f"planner {PLANNER_VERSION}: {chosen} {top['cls']} (score {top['score']:.2f}) "
            f"beats {runner_up['mid']} {runner_up['cls']} "
            f"({runner_up['score']:.2f})"
        )
    for entry in scoreboard:
        entry.pop("_rank", None)
    # Name the vacuum. When every candidate is a re-run of something already
    # green the planner is advancing nothing, and the operator needs that as a
    # fact rather than as a silence. The pick still happens — maintenance is
    # real work and the pulse lane is where it belongs — but the receipt now
    # carries the reason the frontier was not chosen: it had nothing runnable.
    all_canary = bool(scoreboard) and all(
        e.get("cls") == "verified-canary" for e in scoreboard)
    decision.update({
        "chosen": chosen, "reason": reason, "scoreboard": scoreboard[:5],
        "frontier_idle": all_canary,
        "frontier_idle_reason": ALL_CANARY_REASON if all_canary else None,
    })
    return chosen, decision


#: Idle means rest (2026-12-01). When the board holds nothing but canaries
#: (``frontier_idle``) the planner still names the best one, but the scheduler
#: runs at most this many of them per LOCAL day; every other idle turn runs
#: nothing and says so. Before this, ``frontier_idle`` was only recorded: on
#: 12-01 passes 343-345 published A07, A02 and M06 canaries back to back, each
#: receipt carrying ``frontier_idle: true`` and none of them able to change a
#: verdict (in 160 measured passes a canary changed exactly zero). One a day
#: keeps the regression pulse alive at a quarter of the cost and noise.
#:
#: Applied OUTSIDE :func:`plan_turn` on purpose: a rest turn writes no receipt,
#: so there is nothing for ``check_planned_decision`` to re-derive, and the
#: pure scoring law (and every planned block already on the ledger) stays as it
#: is. Only the canary class rests. An open frontier, a due prereg, a never-run
#: rung, a null retry or the hunt on the board means ``frontier_idle`` is false
#: and the turn always runs.
CANARIES_PER_LOCAL_DAY = 1


def canary_rest_reason(
    decision: Mapping,
    canary_stamps: Iterable[str],
    now: datetime | None = None,
    tz=None,
) -> str | None:
    """Why this idle turn should run nothing, or ``None`` to let it run.

    ``canary_stamps`` are the ``generated_at`` stamps of receipts the SCHEDULER
    wrote for a verified canary (their planned block names the chosen mid's
    class ``verified-canary``); manual runs and frontier work never count.
    ``tz`` is the local zone whose calendar day is the budget (default: this
    box's), matching the campaign's anchored local hours and its report dates.
    """
    if not decision.get("frontier_idle"):
        return None
    if now is None:
        now = datetime.now(timezone.utc)
    today = now.astimezone(tz).date()
    ran_today = []
    for stamp in canary_stamps:
        parsed = _parse_stamp(stamp)
        if parsed is not None and parsed.astimezone(tz).date() == today:
            ran_today.append(parsed)
    if len(ran_today) < CANARIES_PER_LOCAL_DAY:
        return None
    return (f"resting: the board is canaries only and {len(ran_today)} canary "
            f"run(s) already landed today ({today.isoformat()} local; budget "
            f"{CANARIES_PER_LOCAL_DAY} a day) — idle means rest, nothing runs "
            f"until a frontier, prereg, never-run or null-retry candidate "
            f"appears or the day turns")


def filter_scheduler_options(
    milestone_id: str, args: list[str],
) -> tuple[list[str], list[str]]:
    """Drop only unsupported scheduler-owned ``--seed``/``--device`` knobs.

    All other arguments are preserved for the target parser to validate.  The
    second return value names dropped options so callers can log the decision
    instead of silently changing a run.
    """
    supported = RUNNER_SCHEDULER_OPTIONS.get(milestone_id, frozenset())
    kept: list[str] = []
    dropped: list[str] = []
    i = 0
    while i < len(args):
        arg = args[i]
        matched = next(
            (
                name for name in ("seed", "device")
                if arg == f"--{name}" or arg.startswith(f"--{name}=")
            ),
            None,
        )
        if matched is None or matched in supported:
            kept.append(arg)
            i += 1
            continue

        dropped.append(f"--{matched}")
        i += 1
        # A bare scheduler option owns its following token only when that token
        # is actually a value.  Malformed input such as ``--seed --quick`` must
        # not make filtering swallow ``--quick`` before the target parser sees
        # it.  Attached values (``--seed=17``) are already contained in ``arg``.
        if (
            arg == f"--{matched}"
            and i < len(args)
            and (
                not args[i].startswith("-")
                or args[i][1:].isdigit()
            )
        ):
            i += 1
    return kept, dropped
