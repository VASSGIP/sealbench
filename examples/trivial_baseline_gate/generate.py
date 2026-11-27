"""Deterministic synthetic generator for the trivial-baseline-gate vignette.

Every table is a toy two-group study: ``n_samples`` samples, a binary
``group`` (half 0, half 1), a continuous nuisance ``covariate`` and
``n_features`` continuous features. All features depend on the covariate.

Three regimes (equal numbers of tables):

* ``exchangeable`` - null: group is independent of everything.
* ``confounded``   - null: group shifts the covariate, the covariate shifts
                     every feature, but group has no direct effect.
* ``signal``       - group directly shifts ``n_true`` features; covariate is
                     independent of group.

Writes ``<out>/tables/<id>.json`` (what the scorer may see) and
``<out>/labels.jsonl`` (ground truth, sealed and locked before scoring).
IDs are hashes, so the regime cannot be read from a file name.
"""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

import numpy as np

REGIMES = ("exchangeable", "confounded", "signal")
N_SAMPLES = 40
N_FEATURES = 30
N_TRUE = 5
EFFECT = 1.2           # direct group effect (in noise-SD units) on true features
CONFOUND_SHIFT = 1.5   # group -> covariate shift in the confounded null


def make_table(rng: np.random.Generator, regime: str) -> tuple[dict, list[int]]:
    group = np.repeat([0, 1], N_SAMPLES // 2)
    rng.shuffle(group)
    covariate = rng.normal(0.0, 1.0, N_SAMPLES)
    if regime == "confounded":
        covariate = covariate + CONFOUND_SHIFT * group
    loadings = rng.uniform(0.5, 1.0, N_FEATURES)
    features = covariate[:, None] * loadings[None, :] + rng.normal(0.0, 1.0, (N_SAMPLES, N_FEATURES))
    true_features: list[int] = []
    if regime == "signal":
        true_features = sorted(rng.choice(N_FEATURES, N_TRUE, replace=False).tolist())
        features[:, true_features] += EFFECT * group[:, None]
    table = {"group": group.tolist(),
             "covariate": np.round(covariate, 6).tolist(),
             "features": np.round(features, 6).tolist()}
    return table, true_features


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--out", required=True)
    ap.add_argument("--seed", type=int, default=20261127)
    ap.add_argument("--n-per-regime", type=int, default=100)
    a = ap.parse_args(argv)

    out = Path(a.out)
    (out / "tables").mkdir(parents=True, exist_ok=False)
    rng = np.random.default_rng(a.seed)
    labels = []
    k = 0
    for regime in REGIMES:
        for _ in range(a.n_per_regime):
            tid = "t" + hashlib.sha256(f"{a.seed}:{k}".encode()).hexdigest()[:12]
            k += 1
            table, true_features = make_table(rng, regime)
            (out / "tables" / f"{tid}.json").write_text(
                json.dumps({"id": tid, **table}, separators=(",", ":")) + "\n")
            labels.append({"id": tid, "regime": regime,
                           "has_signal": int(bool(true_features)),
                           "true_features": true_features})
    labels.sort(key=lambda r: r["id"])
    (out / "labels.jsonl").write_text(
        "".join(json.dumps(r, sort_keys=True, separators=(",", ":")) + "\n" for r in labels))
    print(f"generated {len(labels)} tables ({a.n_per_regime} per regime) with seed {a.seed}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
