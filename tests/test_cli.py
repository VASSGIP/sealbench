"""CLI end-to-end through ``python -m sealbench`` subprocesses."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

from conftest import IDS, git, make_data, write_scores


def sb(repo: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, "-m", "sealbench", "--repo", str(repo), *args],
                          capture_output=True, text=True, cwd=repo)


def test_version():
    p = subprocess.run([sys.executable, "-m", "sealbench", "--version"], capture_output=True, text=True)
    assert p.returncode == 0 and "sealbench 0.1.0" in p.stdout


def test_cli_end_to_end(repo, tmp_path):
    p = sb(repo, "init", "--generator", "gen.py", "--scorer", "scorer.py",
           "--evaluator", "evaluator.py", "--gates", "gates.json", "--commit")
    assert p.returncode == 0, p.stderr
    assert "[1/5] protocol registered" in p.stdout

    make_data(repo)
    p = sb(repo, "guard")
    assert p.returncode == 2 and "seal-labels" in p.stderr

    p = sb(repo, "seal-labels", "--datasets", "data/tables", "--labels", "data/labels.jsonl", "--commit")
    assert p.returncode == 0, p.stderr
    assert "mode 000" in p.stdout

    p = sb(repo, "--json", "guard")
    assert p.returncode == 0 and json.loads(p.stdout)["n_ids"] == len(IDS)

    write_scores(repo)
    p = sb(repo, "seal-scores", "--scores-dir", "data/scores", "--commit")
    assert p.returncode == 0, p.stderr

    p = sb(repo, "log-deviation", "-m", "example", "--category", "test", "--commit")
    assert p.returncode == 0 and "pre-unseal" in p.stdout

    rec = tmp_path / "record"
    git(repo, "worktree", "add", "-q", "--detach", str(rec), "HEAD")
    p = sb(repo, "verify", "--record-repo", str(rec))
    assert p.returncode == 0 and "verify OK" in p.stdout

    out = tmp_path / "out"
    p = sb(repo, "evaluate", "--record-repo", str(rec), "--out", str(out))
    assert p.returncode == 0 and "labels NOT read" in p.stdout

    p = sb(repo, "evaluate", "--record-repo", str(rec), "--out", str(out), "--unseal")
    assert p.returncode == 0, p.stderr
    assert "overall_pass=True" in p.stdout and "PASS" in p.stdout
    summary = json.loads((out / "summary.json").read_text())
    assert summary["overall_pass"] is True

    p = sb(repo, "verify", "--record-repo", str(rec), "--outputs", str(out))
    assert p.returncode == 0, p.stderr

    p = sb(repo, "evaluate", "--record-repo", str(rec), "--out", str(tmp_path / "o2"), "--unseal")
    assert p.returncode == 2 and "already unsealed" in p.stderr


def test_cli_abort_json(repo):
    (repo / "dirty.txt").write_text("x")
    p = sb(repo, "--json", "init", "--generator", "gen.py", "--scorer", "scorer.py",
           "--evaluator", "evaluator.py", "--gates", "gates.json")
    assert p.returncode == 2
    doc = json.loads(p.stdout)
    assert doc["ok"] is False and doc["error"] == "DirtyTreeError"


def test_cli_readable_labels_abort(repo):
    sb(repo, "init", "--generator", "gen.py", "--scorer", "scorer.py",
       "--evaluator", "evaluator.py", "--gates", "gates.json", "--commit")
    make_data(repo)
    sb(repo, "seal-labels", "--datasets", "data/tables", "--labels", "data/labels.jsonl", "--commit")
    os.chmod(repo / "data" / "labels.jsonl", 0o644)
    p = sb(repo, "guard")
    assert p.returncode == 2 and "LabelsReadableError" in p.stderr
