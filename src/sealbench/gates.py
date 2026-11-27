"""Frozen gate definitions (``gates.json``) and their evaluation."""

from __future__ import annotations

import csv
import io
import math
import operator
from pathlib import Path
from typing import Any, Mapping

from .errors import SealError
from .hashing import read_json

SCHEMA = "sealbench.gates/v1"
OPS = {">=": operator.ge, ">": operator.gt, "<=": operator.le,
       "<": operator.lt, "==": operator.eq}


def validate_gates(spec: Any) -> dict:
    """Validate a parsed ``gates.json`` document and return it."""
    if not isinstance(spec, dict):
        raise SealError("gates.json must be a JSON object")
    if spec.get("schema") != SCHEMA:
        raise SealError(f"gates.json: 'schema' must be '{SCHEMA}'")
    gates = spec.get("gates")
    if not isinstance(gates, list) or not gates:
        raise SealError("gates.json: 'gates' must be a non-empty list")
    seen = set()
    for i, g in enumerate(gates):
        if not isinstance(g, dict):
            raise SealError(f"gates.json: gate #{i} must be an object")
        for key in ("name", "metric", "op", "threshold"):
            if key not in g:
                raise SealError(f"gates.json: gate #{i} is missing '{key}'")
        if g["op"] not in OPS:
            raise SealError(f"gates.json: gate '{g['name']}' has unknown op {g['op']!r}")
        thr = g["threshold"]
        if isinstance(thr, bool) or not isinstance(thr, (int, float)) or not math.isfinite(thr):
            raise SealError(f"gates.json: gate '{g['name']}' threshold must be a finite number")
        if g["name"] in seen:
            raise SealError(f"gates.json: duplicate gate name '{g['name']}'")
        seen.add(g["name"])
    params = spec.get("params", {})
    if not isinstance(params, dict):
        raise SealError("gates.json: 'params' must be an object")
    return spec


def load_gates(path: str | Path) -> dict:
    try:
        spec = read_json(path)
    except ValueError as exc:
        raise SealError(f"gates.json is not valid JSON: {exc}") from exc
    return validate_gates(spec)


def apply_gates(spec: Mapping[str, Any], metrics: Mapping[str, Any]) -> list[dict]:
    """Compare the evaluator's metrics with every frozen gate.

    A metric that is missing or not a finite number fails its gate
    (status ``MISSING`` or ``INVALID``) - gates fail closed.
    """
    rows = []
    for g in spec["gates"]:
        value = metrics.get(g["metric"])
        if g["metric"] not in metrics:
            status, passed = "MISSING", False
        elif isinstance(value, bool) or not isinstance(value, (int, float)) \
                or not math.isfinite(value):
            status, passed = "INVALID", False
        else:
            passed = bool(OPS[g["op"]](float(value), float(g["threshold"])))
            status = "PASS" if passed else "FAIL"
        rows.append({"name": g["name"], "metric": g["metric"], "op": g["op"],
                     "threshold": g["threshold"],
                     "value": value if status in ("PASS", "FAIL") else None,
                     "status": status, "passed": passed})
    return rows


def rows_to_csv(rows: list[dict], columns: list[str] | None = None) -> str:
    if not rows:
        return ""
    cols = columns or list(rows[0].keys())
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=cols, lineterminator="\n",
                            extrasaction="ignore")
    writer.writeheader()
    for r in rows:
        writer.writerow({c: ("" if r.get(c) is None else r.get(c)) for c in cols})
    return buf.getvalue()


GATE_COLUMNS = ["name", "metric", "op", "threshold", "value", "status", "passed"]
