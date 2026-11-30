"""Behavioural fixtures for ``scripts/deep-slot.sh`` — the deep lane's wrapper.

On loam, ``windowsill-deep.service`` runs through a drop-in
(``~/.config/systemd/user/windowsill-deep.service.d/10-restore-tree.conf``) whose
ExecStart is ``~/.local/bin/deep-slot``, a symlink to this script. It lived only in
``~/.local/bin`` until 2026-11-30 and moved here byte-identical, beside
``a05-hunt-slot.sh``, which made the same move on 2026-08-18.

Its one job (the 2026-08-27/28 deadlock, ~18 h and 3 campaign passes): the deep job
regenerates tracked aggregates, ``campaign.sh`` refuses a dirty tracked tree, and only
the campaign commits. So after the job the wrapper puts every tracked generated
aggregate back, keeps the untracked receipt for the campaign, and keeps the job's
exit code. These drive the real script against a throwaway repo with a stub
interpreter standing in for ``lab.cli deep`` (the ``LAB_REPO`` / ``LAB_PY`` seams).
"""
import os
import shutil
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "deep-slot.sh"
BASH = shutil.which("bash")
GIT = shutil.which("git")

pytestmark = pytest.mark.skipif(BASH is None or GIT is None, reason="needs bash and git")


def _git(repo, *args):
    return subprocess.run([GIT, "-C", str(repo), *args], check=True,
                          capture_output=True, text=True).stdout


def _make(tmp_path, job_body):
    repo = tmp_path / "lab"
    (repo / "reports").mkdir(parents=True)
    for rel in ("pot.json", "reports/index.html", "reports/latest.html", "MILESTONES.md"):
        (repo / rel).write_text("committed\n")
    _git(repo, "init", "-q")
    _git(repo, "-c", "user.email=t@t", "-c", "user.name=t", "add", "-A")
    _git(repo, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "init")
    py = tmp_path / "fakepy"
    py.write_text("#!/usr/bin/env bash\n" + job_body)
    py.chmod(0o755)
    env = {**os.environ, "LAB_REPO": str(repo), "LAB_PY": str(py)}
    r = subprocess.run([BASH, str(SCRIPT)], env=env, capture_output=True, text=True, timeout=60)
    return repo, r


DIRTY_ALL = ('echo regen > pot.json; echo regen > reports/index.html; '
             'echo regen > reports/latest.html; echo receipt > reports/deep-receipt.json\n')


def test_generated_aggregates_restored_and_receipt_kept(tmp_path):
    repo, r = _make(tmp_path, DIRTY_ALL + "exit 0\n")
    assert r.returncode == 0, r.stderr
    assert _git(repo, "status", "--porcelain", "--untracked-files=no") == ""
    assert (repo / "pot.json").read_text() == "committed\n"
    assert (repo / "reports" / "deep-receipt.json").read_text() == "receipt\n"
    assert "tracked tree clean" in r.stdout


def test_job_failure_still_restores_and_keeps_the_exit_code(tmp_path):
    repo, r = _make(tmp_path, DIRTY_ALL + "exit 7\n")
    assert r.returncode == 7
    assert _git(repo, "status", "--porcelain", "--untracked-files=no") == ""


def test_a_non_generated_tracked_edit_is_left_and_warned(tmp_path):
    """Only the generated aggregates are the wrapper's to restore; anything else is reported."""
    repo, r = _make(tmp_path, "echo edited > MILESTONES.md\nexit 0\n")
    assert (repo / "MILESTONES.md").read_text() == "edited\n"
    assert "WARNING tracked files still dirty" in r.stderr
