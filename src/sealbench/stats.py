"""Statistical helpers for pre-registered gates.

* :func:`clopper_pearson_ci` - exact binomial CI for table-level rates.
* :func:`cluster_bootstrap_ci` - table-level cluster bootstrap CI for a pooled
  feature-level rate (features inside one table are not independent, so the
  table is the resampling unit).
* :func:`balanced_accuracy` and :func:`trivial_baseline_margin` - does a
  candidate beat simple one-line baselines by a locked margin?
* :func:`check_tautological_metric` - flags metrics that are true by
  construction, so they are reported as software-correctness checks rather
  than as empirical claims.
"""

from __future__ import annotations

import math
import warnings
from dataclasses import asdict, dataclass, field
from typing import Any, Callable, Mapping, Sequence

import numpy as np
from scipy import stats as _st


# --------------------------------------------------------------------------
# Clopper-Pearson
# --------------------------------------------------------------------------
@dataclass(frozen=True)
class RateCI:
    k: int
    n: int
    estimate: float
    lower: float
    upper: float
    alpha: float
    method: str = "clopper-pearson"

    def to_dict(self) -> dict:
        return asdict(self)


def clopper_pearson_ci(k: int, n: int, alpha: float = 0.05) -> RateCI:
    """Exact (Clopper-Pearson) two-sided ``1 - alpha`` CI for ``k`` of ``n``.

    ``n == 0`` gives an undefined estimate (NaN) and the uninformative
    interval ``[0, 1]``. ``k == 0`` has lower bound exactly 0 and ``k == n``
    has upper bound exactly 1.
    """
    k, n = int(k), int(n)
    if n < 0 or k < 0 or k > n:
        raise ValueError(f"need 0 <= k <= n, got k={k}, n={n}")
    if not 0.0 < alpha < 1.0:
        raise ValueError("alpha must be in (0, 1)")
    if n == 0:
        return RateCI(k, n, math.nan, 0.0, 1.0, alpha)
    lower = 0.0 if k == 0 else float(_st.beta.ppf(alpha / 2, k, n - k + 1))
    upper = 1.0 if k == n else float(_st.beta.ppf(1 - alpha / 2, k + 1, n - k))
    return RateCI(k, n, k / n, lower, upper, alpha)


# --------------------------------------------------------------------------
# Table-level cluster bootstrap
# --------------------------------------------------------------------------
@dataclass(frozen=True)
class BootstrapCI:
    estimate: float
    lower: float
    upper: float
    alpha: float
    n_resamples: int
    n_valid_draws: int
    n_empty_draws: int
    n_tables: int
    n_tables_zero_hits: int
    n_tables_empty: int
    total_hits: int
    total_features: int
    seed: int
    method: str = "table-cluster-bootstrap-percentile"

    def to_dict(self) -> dict:
        return asdict(self)


def cluster_bootstrap_ci(table_hits: Sequence[int], table_totals: Sequence[int],
                         n_resamples: int = 2000, alpha: float = 0.05,
                         seed: int = 0) -> BootstrapCI:
    """Percentile CI for the pooled rate ``sum(hits) / sum(totals)``.

    Tables (clusters) are resampled with replacement. Tables with zero hits
    are kept (they are informative) and counted in ``n_tables_zero_hits``.
    A draw whose pooled denominator is zero is skipped and counted in
    ``n_empty_draws``; the interval is computed over non-empty draws only.
    Results are deterministic for a given ``seed``.
    """
    hits = np.asarray(table_hits, dtype=np.int64).ravel()
    totals = np.asarray(table_totals, dtype=np.int64).ravel()
    if hits.shape != totals.shape:
        raise ValueError("table_hits and table_totals must have the same length")
    if np.any(hits < 0) or np.any(totals < 0) or np.any(hits > totals):
        raise ValueError("need 0 <= hits <= totals for every table")
    if n_resamples < 1:
        raise ValueError("n_resamples must be >= 1")
    if not 0.0 < alpha < 1.0:
        raise ValueError("alpha must be in (0, 1)")

    n = int(hits.size)
    total_h, total_t = int(hits.sum()), int(totals.sum())
    common = dict(alpha=alpha, n_resamples=int(n_resamples), n_tables=n,
                  n_tables_zero_hits=int(np.sum(hits == 0)),
                  n_tables_empty=int(np.sum(totals == 0)),
                  total_hits=total_h, total_features=total_t, seed=int(seed))
    if n == 0 or total_t == 0:
        return BootstrapCI(estimate=math.nan, lower=math.nan, upper=math.nan,
                           n_valid_draws=0, n_empty_draws=int(n_resamples) if n else 0,
                           **common)

    rng = np.random.default_rng(seed)
    idx = rng.integers(0, n, size=(int(n_resamples), n))
    num = hits[idx].sum(axis=1)
    den = totals[idx].sum(axis=1)
    ok = den > 0
    rates = num[ok] / den[ok]
    if rates.size == 0:
        lo = hi = math.nan
    else:
        lo = float(np.quantile(rates, alpha / 2))
        hi = float(np.quantile(rates, 1 - alpha / 2))
    return BootstrapCI(estimate=total_h / total_t, lower=lo, upper=hi,
                       n_valid_draws=int(ok.sum()), n_empty_draws=int((~ok).sum()),
                       **common)


# --------------------------------------------------------------------------
# Balanced accuracy and trivial baselines
# --------------------------------------------------------------------------
def _binary(name: str, values: Sequence[Any]) -> np.ndarray:
    arr = np.asarray(values)
    if arr.ndim != 1:
        raise ValueError(f"{name} must be one-dimensional")
    if arr.size and not np.all(np.isin(arr, [0, 1, True, False])):
        raise ValueError(f"{name} must contain only 0/1 values")
    return arr.astype(int)


def balanced_accuracy(y_true: Sequence[int], y_pred: Sequence[int]) -> float:
    """Mean of per-class recall over the classes present in ``y_true``.

    For binary labels with both classes present this is
    ``(sensitivity + specificity) / 2``. Any constant prediction scores 0.5
    when both classes are present.
    """
    t, p = _binary("y_true", y_true), _binary("y_pred", y_pred)
    if t.shape != p.shape:
        raise ValueError("y_true and y_pred must have the same length")
    if t.size == 0:
        raise ValueError("balanced_accuracy of an empty set is undefined")
    recalls = [float(np.mean(p[t == c] == c)) for c in (0, 1) if np.any(t == c)]
    return float(np.mean(recalls))


@dataclass(frozen=True)
class MarginResult:
    candidate_ba: float
    baseline_ba: dict
    best_baseline: str
    best_baseline_ba: float
    margin_observed: float
    margin_required: float
    passes: bool
    n: int

    def to_dict(self) -> dict:
        return asdict(self)


def trivial_baseline_margin(y_true: Sequence[int], candidate_pred: Sequence[int],
                            baseline_preds: Mapping[str, Sequence[int]],
                            margin: float) -> MarginResult:
    """Does the candidate beat *every* trivial baseline by ``margin``?

    ``margin_observed = BA(candidate) - max_b BA(baseline_b)``; the gate
    passes when ``margin_observed >= margin``.
    """
    if not baseline_preds:
        raise ValueError("at least one trivial baseline is required")
    cand = balanced_accuracy(y_true, candidate_pred)
    bas = {name: balanced_accuracy(y_true, pred)
           for name, pred in sorted(baseline_preds.items())}
    best = max(bas, key=lambda k: (bas[k], k))
    observed = cand - bas[best]
    return MarginResult(candidate_ba=cand, baseline_ba=bas, best_baseline=best,
                        best_baseline_ba=bas[best], margin_observed=observed,
                        margin_required=float(margin),
                        passes=bool(observed >= margin - 1e-12),
                        n=int(len(np.asarray(y_true))))


# --------------------------------------------------------------------------
# Tautology check
# --------------------------------------------------------------------------
class TautologyWarning(UserWarning):
    """A metric is true by construction; report it as a software check."""


@dataclass
class TautologyReport:
    name: str
    is_tautological: bool
    flags: list = field(default_factory=list)
    value: float | None = None
    note: str = ""

    def to_dict(self) -> dict:
        return asdict(self)


def check_tautological_metric(y_true: Sequence[int], y_pred: Sequence[int], *,
                              name: str = "metric",
                              label_rule: Callable[[Any], Sequence[int]] | None = None,
                              rule_inputs: Any = None,
                              warn: bool = True) -> TautologyReport:
    """Flag a metric whose value is fixed by construction.

    Flags raised:

    * ``degenerate_prediction`` - ``y_pred`` is constant, so any accuracy-type
      metric measures class balance, not detection.
    * ``degenerate_truth`` - ``y_true`` has a single class, so one of
      sensitivity/specificity is undefined.
    * ``algebraic_identity`` - ``label_rule(rule_inputs)`` reproduces both the
      labels and the predictions exactly: the detector *is* the rule that
      defined the labels (for example, sensitivity on planted artefacts that
      are flagged by the same rule that planted them), so agreement is 1.0 by
      definition.
    * ``perfect_agreement`` - informational; predictions equal labels exactly.

    The metric is tautological if ``degenerate_prediction`` or
    ``algebraic_identity`` is raised. A :class:`TautologyWarning` is emitted
    in that case (unless ``warn=False``).
    """
    t, p = _binary("y_true", y_true), _binary("y_pred", y_pred)
    if t.shape != p.shape:
        raise ValueError("y_true and y_pred must have the same length")
    flags: list[str] = []
    if p.size and np.unique(p).size == 1:
        flags.append("degenerate_prediction")
    if t.size and np.unique(t).size == 1:
        flags.append("degenerate_truth")
    if label_rule is not None:
        derived = _binary("label_rule output", label_rule(rule_inputs))
        if derived.shape == t.shape and np.array_equal(derived, t) and np.array_equal(derived, p):
            flags.append("algebraic_identity")
    if t.size and np.array_equal(t, p):
        flags.append("perfect_agreement")
    taut = "degenerate_prediction" in flags or "algebraic_identity" in flags
    value = float(np.mean(t == p)) if t.size else None
    note = ""
    if taut:
        note = (f"'{name}' is tautological by construction ({', '.join(flags)}); "
                "report it as a software-correctness check, not an empirical claim.")
        if warn:
            warnings.warn(note, TautologyWarning, stacklevel=2)
    return TautologyReport(name=name, is_tautological=taut, flags=flags,
                           value=value, note=note)
