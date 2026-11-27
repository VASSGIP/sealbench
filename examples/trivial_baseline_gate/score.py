"""Blind scorer for the vignette: one candidate detector + trivial baselines.

The scorer never sees labels. Before reading any table it calls
``sealbench.protocol.guard`` so it refuses to run unless the labels are
sealed, committed and locked (chmod 000).

Candidate: per-feature OLS ``feature ~ 1 + group + covariate``; two-sided
t-test on the group coefficient; Benjamini-Hochberg at q = 0.05. The table is
called "signal" if at least one feature survives.

Trivial one-line baselines (the candidate must beat all of them):

* ``always_signal``       - call every table signal.
* ``always_null``         - call every table null.
* ``covariate_imbalance`` - call signal if |corr(group, covariate)| > 0.3.
* ``unadjusted_any``      - call signal if any per-feature Welch t-test,
                            ignoring the covariate, has p < 0.05 / n_features.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import numpy as np
from scipy import stats

from sealbench.protocol import guard

BH_Q = 0.05


def bh_reject(p: np.ndarray, q: float) -> np.ndarray:
    m = p.size
    order = np.argsort(p, kind="mergesort")
    thresh = q * np.arange(1, m + 1) / m
    passed = p[order] <= thresh
    reject = np.zeros(m, dtype=bool)
    if passed.any():
        kmax = np.max(np.nonzero(passed)[0])
        reject[order[: kmax + 1]] = True
    return reject


def adjusted_group_pvalues(group: np.ndarray, cov: np.ndarray, y: np.ndarray) -> np.ndarray:
    n = group.size
    x = np.column_stack([np.ones(n), group, cov])
    beta, *_ = np.linalg.lstsq(x, y, rcond=None)
    resid = y - x @ beta
    dof = n - x.shape[1]
    sigma2 = (resid ** 2).sum(axis=0) / dof
    xtx_inv = np.linalg.inv(x.T @ x)
    se = np.sqrt(sigma2 * xtx_inv[1, 1])
    t = beta[1] / se
    return 2.0 * stats.t.sf(np.abs(t), dof)


def score_table(t: dict) -> dict:
    g = np.asarray(t["group"], dtype=float)
    c = np.asarray(t["covariate"], dtype=float)
    y = np.asarray(t["features"], dtype=float)
    m = y.shape[1]
    p_adj = adjusted_group_pvalues(g, c, y)
    hits = np.nonzero(bh_reject(p_adj, BH_Q))[0].tolist()
    p_raw = stats.ttest_ind(y[g == 1], y[g == 0], axis=0, equal_var=False).pvalue
    return {
        "id": t["id"],
        "n_features": int(m),
        "candidate": {"call": int(len(hits) > 0), "hits": hits, "n_hits": len(hits)},
        "baselines": {
            "always_signal": 1,
            "always_null": 0,
            "covariate_imbalance": int(abs(np.corrcoef(g, c)[0, 1]) > 0.3),
            "unadjusted_any": int(bool(np.any(p_raw < 0.05 / m))),
        },
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="blind scorer")
    ap.add_argument("--datasets", required=True)
    ap.add_argument("--out", required=True)
    a = ap.parse_args(argv)
    guard(".")  # refuses unless labels are sealed, committed and chmod 000
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    files = sorted(Path(a.datasets).glob("*.json"))
    for f in files:
        rec = score_table(json.loads(f.read_text()))
        (out / f"{rec['id']}.json").write_text(json.dumps(rec, sort_keys=True) + "\n")
    print(f"scored {len(files)} tables blind", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
