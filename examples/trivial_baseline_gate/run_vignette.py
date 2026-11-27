#!/usr/bin/env python3
"""Run the full five-step sealbench protocol on synthetic data, end to end.

Creates a fresh temporary git repository, copies the vignette's generator,
scorer, evaluator and gates into it, and runs:

  init -> generate -> seal-labels -> guard/score -> seal-scores
  -> log-deviation -> detached record checkout -> verify
  -> evaluate (dry run) -> evaluate --unseal -> verify --outputs
  -> a second unseal attempt (must be refused), also after deleting
     the local seal/unsealed.json marker

Usage:  python examples/trivial_baseline_gate/run_vignette.py [--keep] [--workdir DIR]
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
SRC = HERE.parents[1] / "src"
PROTOCOL_FILES = ("generate.py", "score.py", "evaluate_gates.py", "gates.json")
SEED = 20261127


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--workdir", help="use this (new) directory instead of a temp dir")
    ap.add_argument("--keep", action="store_true", help="keep the work directory")
    ap.add_argument("--n-per-regime", type=int, default=100)
    a = ap.parse_args(argv)

    work = Path(a.workdir).resolve() if a.workdir else Path(tempfile.mkdtemp(prefix="sealbench-vignette-"))
    work.mkdir(parents=True, exist_ok=True)
    run, record, out = work / "run", work / "record", work / "out"
    run.mkdir()
    env = dict(os.environ)
    env["PYTHONPATH"] = str(SRC) + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    env["PYTHONWARNINGS"] = "default"

    def sh(*args: str, cwd: Path = run, expect: int = 0, show: bool = True) -> str:
        proc = subprocess.run(list(args), cwd=cwd, env=env, capture_output=True, text=True)
        text = (proc.stdout + proc.stderr).replace(str(work), "<work>")
        if show and text.strip():
            print(text.rstrip())
        if proc.returncode != expect:
            raise SystemExit(f"command {args} exited {proc.returncode}, expected {expect}")
        return proc.stdout

    def sb(*args: str, expect: int = 0) -> str:
        print(f"\n$ sealbench {shlex.join(args)}".replace(str(work), "<work>"))
        return sh(sys.executable, "-m", "sealbench", *args, expect=expect)

    try:
        sh("git", "init", "-q", "-b", "main")
        sh("git", "config", "user.name", "sealbench vignette")
        sh("git", "config", "user.email", "vignette@example.invalid")
        for f in PROTOCOL_FILES:
            shutil.copy2(HERE / f, run / f)
        (run / ".gitignore").write_text("data/\n")
        sh("git", "add", ".gitignore", *PROTOCOL_FILES)
        sh("git", "commit", "-q", "-m", "vignette: generator, scorer, evaluator, gates")

        sb("init", "--generator", "generate.py", "--scorer", "score.py",
           "--evaluator", "evaluate_gates.py", "--gates", "gates.json", "--commit")
        print(f"\n$ python generate.py --out data --seed {SEED}")
        sh(sys.executable, "generate.py", "--out", "data", "--seed", str(SEED),
           "--n-per-regime", str(a.n_per_regime))
        sb("seal-labels", "--datasets", "data/tables", "--labels", "data/labels.jsonl",
           "--generator-arg", f"seed={SEED}", "--generator-arg", f"n_per_regime={a.n_per_regime}",
           "--commit")
        sb("guard")
        sb("score", "--out", "data/scores")
        sb("seal-scores", "--scores-dir", "data/scores", "--commit")
        sb("log-deviation", "--category", "demonstration", "--commit", "-m",
           "Demonstration entry: the vignette logs one example deviation to show the "
           "mechanism. No protocol step was changed.")

        print(f"\n$ git worktree add --detach {record.name} HEAD")
        sh("git", "worktree", "add", "-q", "--detach", str(record), "HEAD", show=False)
        sb("verify", "--record-repo", str(record))
        sb("evaluate", "--record-repo", str(record), "--out", str(out))
        sb("evaluate", "--record-repo", str(record), "--out", str(out), "--unseal")
        sb("verify", "--record-repo", str(record), "--outputs", str(out))
        print("\n# a second unseal must be refused:")
        sb("evaluate", "--record-repo", str(record), "--out", str(work / "out2"), "--unseal",
           expect=2)
        print("\n# deleting the local marker does not reset it (the git ref remains):")
        print("$ rm seal/unsealed.json")
        (run / "seal" / "unsealed.json").unlink()
        sb("evaluate", "--record-repo", str(record), "--out", str(work / "out3"), "--unseal",
           expect=2)

        summary = json.loads((out / "summary.json").read_text())
        rep = summary["report"]
        print("\n================ vignette results ================")
        print(f"overall_pass = {summary['overall_pass']}  (n_ids = {summary['n_ids']})")
        for null, m in rep["margins"].items():
            print(f"signal+{null}: candidate BA = {m['candidate_ba']:.4f}; best trivial baseline "
                  f"= {m['best_baseline']} (BA {m['best_baseline_ba']:.4f}); margin = "
                  f"{m['margin_observed']:.4f} (required >= {m['margin_required']})")
        for regime, ci in rep["table_level"].items():
            print(f"table-level calls, {regime}: {ci['k']}/{ci['n']} = {ci['estimate']:.4f} "
                  f"[CP 95% {ci['lower']:.4f}, {ci['upper']:.4f}]")
        for name, b in rep["feature_level"].items():
            print(f"feature-level {name}: {b['total_hits']}/{b['total_features']} = "
                  f"{b['estimate']:.5f} [cluster bootstrap 95% {b['lower']:.5f}, {b['upper']:.5f}; "
                  f"{b['n_resamples']} resamples, {b['n_tables_zero_hits']}/{b['n_tables']} tables with zero hits]")
        for t in rep["tautology_checks"]:
            print(f"tautology check {t['name']}: tautological={t['is_tautological']} "
                  f"flags={t['flags']} value={t['value']}")
        print("gates.csv:")
        print((out / "gates.csv").read_text().rstrip())
        print(f"summary.json sha256 = {hashlib.sha256((out / 'summary.json').read_bytes()).hexdigest()}")
    finally:
        if not a.keep:
            if record.exists():
                subprocess.run(["git", "worktree", "remove", "--force", str(record)], cwd=run,
                               capture_output=True)
            shutil.rmtree(work, ignore_errors=True)
        else:
            print(f"\nwork directory kept at {work}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
