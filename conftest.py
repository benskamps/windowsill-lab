"""Make a bare `pytest` test the tree it is run from.

STR-9: `lab` is installed editable, and an editable install points at exactly ONE
tree (the primary clone). Without this file a bare `pytest` inside a git worktree
collected that worktree's *tests* and ran them against the primary clone's *code* —
two different checkouts, reported green. CI never saw it, because
.github/workflows/ci.yml sets PYTHONPATH=src explicitly; only humans and agents
working in worktrees were affected, and they got a silent false result.

Prepending ./src here — rather than `[tool.pytest.ini_options] pythonpath = ["src"]` —
anchors the fix to the location of THIS file, so it holds for every invocation
form (`pytest`, `pytest tests/`, `python -m pytest` from a subdirectory) instead
of depending on pytest resolving its rootdir to the same tree the tests live in.
tests/test_import_hygiene.py is the tripwire that proves it still works.
"""
import sys
from pathlib import Path

SRC = Path(__file__).resolve().parent / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))


import pytest


@pytest.fixture(autouse=True)
def _prereg_registry_off():
    """Planner v4: `lab next` consults the LIVE pre-registration registry
    (curriculum.PREREG_RUNS) against the receipts dir it is pointed at. Every
    scheduler test that builds its own tmp receipts dir would otherwise see a
    real registered prereg as "due" (its graded receipt is not in the fixture)
    and pick it instead of what the test is about. Pinned off suite-wide; the
    tests about preregs (tests/test_planner_v4.py) re-enable it explicitly.

    A private MonkeyPatch, not the shared `monkeypatch` fixture: requesting the
    shared one from an autouse fixture reorders teardown for every test.
    """
    # curriculum is stdlib-only, so importing it here is cheap and pulls in no
    # engine; patching the pure function covers every caller, including a
    # test that imports lab.cli lazily.
    try:
        from lab import curriculum
    except Exception:  # noqa: BLE001 — never let the pin break collection
        yield
        return
    mp = pytest.MonkeyPatch()
    mp.setattr(curriculum, "prereg_due", lambda *_a, **_k: [])
    try:
        yield
    finally:
        mp.undo()


#: Scheduler knobs a box's campaign unit exports into its own environment.
#: ``lab selftest`` runs pytest as a child of windowsill-campaign.service, so
#: every test inherited them: loam's unit sets ``LAB_NEXT_SKIP=A05`` (its hunt
#: lane owns A05), and from 2026-11-30, the first night the suite finished
#: inside its timeout, six planner tests failed on that box alone. They assert
#: what a box WITHOUT a declared lane does; the unit's env answered for them.
#: The code was right and so were the tests; the harness was not hermetic. A
#: test that is ABOUT one of these sets it itself with ``monkeypatch.setenv``.
SCHEDULER_ENV = ("LAB_NEXT_SKIP", "LAB_NEXT_IDLE_FILE", "LAB_NEXT_REST_FILE")


@pytest.fixture(autouse=True)
def _scheduler_env_off():
    mp = pytest.MonkeyPatch()
    for name in SCHEDULER_ENV:
        mp.delenv(name, raising=False)
    try:
        yield
    finally:
        mp.undo()
