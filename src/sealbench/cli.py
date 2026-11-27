"""Command-line interface: ``sealbench <command> ...``."""

from __future__ import annotations

import argparse
import json
import sys

from . import __version__, protocol
from .errors import SealError
from .hashing import pretty_json


def _print(obj, as_json: bool, lines: list[str]) -> None:
    if as_json:
        sys.stdout.write(pretty_json(obj))
    else:
        for ln in lines:
            print(ln)


def _run_init(a):
    r = protocol.init(a.repo, a.generator, a.scorer, a.evaluator, a.gates, commit=a.commit)
    lines = [f"[1/5] protocol registered: protocol_hash={r['protocol_hash']}",
             f"      thresholds_sha256={r['thresholds_sha256']}"]
    lines += [f"      {k}: {v['path']} {v['sha256'][:12]}" for k, v in r["files"].items()]
    lines.append(f"      committed: {r['commit']}" if "commit" in r
                 else f"      next: git add {protocol.PROTOCOL} && git commit")
    return r, lines


def _run_seal_labels(a):
    gargs = {}
    for item in a.generator_arg or []:
        key, sep, value = item.partition("=")
        if not sep or not key:
            raise SealError(f"--generator-arg must be KEY=VALUE, got {item!r}")
        gargs[key] = value
    r = protocol.seal_labels(a.repo, a.datasets, a.labels, commit=a.commit, generator_args=gargs)
    lines = [f"[2/5] labels sealed: {r['n_ids']} IDs",
             f"      manifest_sha256={r['manifest_sha256']}",
             f"      labels_sha256={r['labels_sha256']}",
             f"      {r['labels_file']} locked (mode {r['lock']['mode']})"]
    if r["generator_args"]:
        lines.append("      generator_args recorded: " +
                     ", ".join(f"{k}={v}" for k, v in r["generator_args"].items()))
    lines.append(f"      committed: {r['commit']}" if "commit" in r else
                 f"      next: git add {protocol.MANIFEST} {protocol.SEALED_LABELS} && git commit")
    return r, lines


def _run_guard(a):
    r = protocol.guard(a.repo)
    return r, [f"[3/5] guard OK: {r['n_ids']} IDs, labels locked "
               f"(mode {r['labels_lock']['mode']}), HEAD {r['head'][:12]}; blind scoring allowed"]


def _run_score(a):
    r = protocol.score(a.repo, a.out, a.scorer_args)
    return r, [f"[3/5] guard OK; registered scorer finished -> {a.out}"]


def _run_seal_scores(a):
    r = protocol.seal_scores(a.repo, a.scores_dir, commit=a.commit)
    lines = [f"[4/5] scores sealed: {r['n_ids']} IDs (complete)",
             f"      scores_sha256={r['scores_sha256']}",
             f"      labels still locked (mode {r['labels_lock']['mode']})"]
    lines.append(f"      committed: {r['commit']}" if "commit" in r else
                 f"      next: git add {protocol.SCORES} {protocol.SEALED_SCORES} && git commit")
    return r, lines


def _run_log_deviation(a):
    r = protocol.log_deviation(a.repo, a.message, a.category, commit=a.commit)
    lines = [f"deviation logged ({r['phase']}, stage {r['stage']}) at {r['timestamp_utc']}"]
    if "commit" in r:
        lines.append(f"      committed: {r['commit']}")
    return r, lines


def _run_verify(a):
    r = protocol.verify(a.repo, a.record_repo, a.outputs)
    lines = [f"verify OK - stage {r['stage']}, HEAD {r['head'][:12]}"]
    lines += [f"  ok: {c}" for c in r["checks"]]
    return r, lines


def _run_evaluate(a):
    r = protocol.evaluate(a.repo, a.out, a.record_repo, unseal=a.unseal,
                          allow_reevaluate=a.allow_reevaluate)
    if not a.unseal:
        lines = ["[5/5] all pre-unseal checks passed; labels NOT read."]
        lines += [f"  ok: {c}" for c in r["checks"]]
        lines.append("  re-run with --unseal to evaluate the frozen gates (once).")
        return r, lines
    s = r["summary"]
    lines = [f"[5/5] evaluated {s['n_ids']} IDs; overall_pass={s['overall_pass']}"]
    for g in s["gates"]:
        v = "NA" if g["value"] is None else f"{g['value']:.4f}"
        lines.append(f"  {g['status']:7s} {g['name']}: {g['metric']} = {v} "
                     f"(required {g['op']} {g['threshold']})")
    lines.append(f"  outputs: {r['out']} (provenance sha256 {r['provenance_sha256'][:12]})")
    return r, lines


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="sealbench",
        description="Commitment protocol for honest benchmarks. "
                    "The seal is a commitment, not secrecy.")
    p.add_argument("--version", action="version", version=f"sealbench {__version__}")
    p.add_argument("--repo", default=".", help="run repository (default: current directory)")
    p.add_argument("--json", action="store_true", help="print machine-readable JSON")
    sub = p.add_subparsers(dest="command", required=True)

    s = sub.add_parser("init", help="step 1: register and freeze generator/scorer/evaluator/gates")
    s.add_argument("--generator", required=True)
    s.add_argument("--scorer", required=True)
    s.add_argument("--evaluator", required=True, help="Python file defining evaluate(labels, scores, params)")
    s.add_argument("--gates", required=True, help="gates.json with frozen thresholds")
    s.add_argument("--commit", action="store_true", help="git-commit the protocol lock")
    s.set_defaults(func=_run_init)

    s = sub.add_parser("seal-labels", help="step 2: hash manifest + labels, chmod 000 labels")
    s.add_argument("--datasets", required=True, help="directory of dataset files (ID = file stem)")
    s.add_argument("--labels", required=True, help="labels.jsonl (one {'id': ...} object per line)")
    s.add_argument("--generator-arg", action="append", metavar="KEY=VALUE",
                   help="record a generator argument (e.g. seed=123) in sealed_labels.json; repeatable")
    s.add_argument("--commit", action="store_true")
    s.set_defaults(func=_run_seal_labels)

    s = sub.add_parser("guard", help="step 3: pre-scoring check (exit 0 only if scoring is allowed)")
    s.set_defaults(func=_run_guard)

    s = sub.add_parser("score", help="step 3: run the registered scorer after the guard passes")
    s.add_argument("--out", required=True, help="directory for per-table score files")
    s.add_argument("scorer_args", nargs="*", help="extra arguments passed to the scorer (after --)")
    s.set_defaults(func=_run_score)

    s = sub.add_parser("seal-scores", help="step 4: aggregate, completeness-check and hash scores")
    s.add_argument("--scores-dir", required=True, help="directory of per-table <id>.json score files")
    s.add_argument("--commit", action="store_true")
    s.set_defaults(func=_run_seal_scores)

    s = sub.add_parser("log-deviation", help="append a timestamped deviation entry")
    s.add_argument("--message", "-m", required=True)
    s.add_argument("--category", default="other")
    s.add_argument("--commit", action="store_true")
    s.set_defaults(func=_run_log_deviation)

    s = sub.add_parser("verify", help="read-only audit of a run (never mutates state)")
    s.add_argument("--record-repo", help="clean detached checkout holding the committed seals")
    s.add_argument("--outputs", help="evaluation output directory to check against provenance.json")
    s.set_defaults(func=_run_verify)

    s = sub.add_parser("evaluate", help="step 5: verify all hashes, then (with --unseal) evaluate gates")
    s.add_argument("--out", required=True, help="new or empty output directory")
    s.add_argument("--record-repo", help="clean detached checkout holding the committed seals")
    s.add_argument("--unseal", action="store_true", help="actually read the labels and evaluate")
    s.add_argument("--allow-reevaluate", action="store_true",
                   help="permit a second unseal (recorded in provenance)")
    s.set_defaults(func=_run_evaluate)
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        result, lines = args.func(args)
    except SealError as exc:
        if args.json:
            sys.stdout.write(json.dumps({"ok": False, "error": type(exc).__name__,
                                         "message": str(exc)}, indent=2) + "\n")
        print(f"sealbench {args.command}: ABORT [{type(exc).__name__}] {exc}", file=sys.stderr)
        return 2
    _print(result, args.json, lines)
    return 0
