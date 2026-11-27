"""Shared fixtures: tiny throw-away protocol repositories."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

from sealbench import protocol

GEN = '''"""toy generator"""
import json, sys
from pathlib import Path
out = Path(sys.argv[1])
'''

SCORER = '''"""toy scorer: predicts 1 when the table value is positive"""
import json, sys
from pathlib import Path
'''

EVALUATOR = '''
def evaluate(labels, scores, params):
    ids = sorted(labels)
    acc = sum(int(scores[i]["pred"] == labels[i]["y"]) for i in ids) / len(ids)
    return {"metrics": {"accuracy": acc, "n": len(ids)},
            "report": {"ids": ids},
            "tables": {"per_id.csv": [{"id": i, "y": labels[i]["y"], "pred": scores[i]["pred"]}
                                      for i in ids]}}
'''

GATES = {"schema": "sealbench.gates/v1", "params": {},
         "gates": [{"name": "G_acc", "metric": "accuracy", "op": ">=", "threshold": 0.5}]}

IDS = ["a01", "a02", "a03", "a04", "a05", "a06"]


def git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], check=True,
                          capture_output=True, text=True).stdout.strip()


def commit_all(repo: Path, msg: str = "update") -> str:
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", msg)
    return git(repo, "rev-parse", "HEAD")


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    r = tmp_path / "run"
    r.mkdir()
    git(r, "init", "-q", "-b", "main")
    git(r, "config", "user.name", "Test")
    git(r, "config", "user.email", "test@example.invalid")
    (r / "gen.py").write_text(GEN)
    (r / "scorer.py").write_text(SCORER)
    (r / "evaluator.py").write_text(EVALUATOR)
    (r / "gates.json").write_text(json.dumps(GATES, indent=2) + "\n")
    (r / ".gitignore").write_text("data/\n")
    commit_all(r, "protocol files")
    return r


def do_init(repo: Path, commit: bool = True) -> dict:
    return protocol.init(repo, str(repo / "gen.py"), str(repo / "scorer.py"),
                         str(repo / "evaluator.py"), str(repo / "gates.json"), commit=commit)


def make_data(repo: Path, ids=IDS, label_ids=None) -> None:
    tables = repo / "data" / "tables"
    tables.mkdir(parents=True, exist_ok=True)
    for k, i in enumerate(ids):
        (tables / f"{i}.json").write_text(json.dumps({"id": i, "value": (-1) ** k * (k + 1)}))
    rows = [{"id": i, "y": int(k % 2 == 0)} for k, i in enumerate(label_ids or ids)]
    (repo / "data" / "labels.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))


def do_seal_labels(repo: Path, commit: bool = True) -> dict:
    return protocol.seal_labels(repo, str(repo / "data" / "tables"),
                                str(repo / "data" / "labels.jsonl"), commit=commit)


def write_scores(repo: Path, ids=IDS, name: str = "scores") -> Path:
    d = repo / "data" / name
    d.mkdir(parents=True, exist_ok=True)
    for k, i in enumerate(ids):
        (d / f"{i}_{k}.json").write_text(json.dumps({"id": i, "pred": int(k % 2 == 0)}))
    return d


def labels_path(repo: Path) -> Path:
    return repo / "data" / "labels.jsonl"


@pytest.fixture
def labelled(repo: Path) -> Path:
    do_init(repo)
    make_data(repo)
    do_seal_labels(repo)
    return repo


@pytest.fixture
def sealed(labelled: Path) -> Path:
    d = write_scores(labelled)
    protocol.seal_scores(labelled, str(d), commit=True)
    return labelled


@pytest.fixture(autouse=True)
def _unlock_on_teardown(tmp_path: Path):
    yield
    for p in tmp_path.rglob("labels.jsonl"):
        try:
            os.chmod(p, 0o644)
        except OSError:
            pass
