"""Statistical helpers: known values, edge cases, determinism."""

from __future__ import annotations

import math
import warnings

import numpy as np
import pytest
from scipy import stats as st

from sealbench.stats import (TautologyWarning, balanced_accuracy, check_tautological_metric,
                             clopper_pearson_ci, cluster_bootstrap_ci, trivial_baseline_margin)


# ---------------------------------------------------------------- Clopper-Pearson
@pytest.mark.parametrize("k,n", [(1, 10), (5, 100), (37, 50), (3, 7)])
def test_cp_matches_scipy_exact(k, n):
    ci = clopper_pearson_ci(k, n)
    ref = st.binomtest(k, n).proportion_ci(confidence_level=0.95, method="exact")
    assert ci.lower == pytest.approx(ref.low, abs=1e-12)
    assert ci.upper == pytest.approx(ref.high, abs=1e-12)
    assert ci.estimate == k / n


def test_cp_k_zero():
    ci = clopper_pearson_ci(0, 10)
    assert ci.lower == 0.0
    assert ci.upper == pytest.approx(1 - 0.025 ** (1 / 10))


def test_cp_k_equals_n():
    ci = clopper_pearson_ci(10, 10)
    assert ci.upper == 1.0
    assert ci.lower == pytest.approx(0.025 ** (1 / 10))


def test_cp_n_zero():
    ci = clopper_pearson_ci(0, 0)
    assert math.isnan(ci.estimate) and ci.lower == 0.0 and ci.upper == 1.0


def test_cp_symmetry_and_alpha():
    a, b = clopper_pearson_ci(3, 20), clopper_pearson_ci(17, 20)
    assert a.lower == pytest.approx(1 - b.upper) and a.upper == pytest.approx(1 - b.lower)
    wide, narrow = clopper_pearson_ci(5, 50, alpha=0.01), clopper_pearson_ci(5, 50, alpha=0.2)
    assert wide.lower < narrow.lower and wide.upper > narrow.upper


@pytest.mark.parametrize("k,n,alpha", [(-1, 5, 0.05), (6, 5, 0.05), (1, 5, 0.0), (1, 5, 1.0)])
def test_cp_invalid(k, n, alpha):
    with pytest.raises(ValueError):
        clopper_pearson_ci(k, n, alpha)


# ---------------------------------------------------------------- cluster bootstrap
def test_bootstrap_deterministic_and_seeded():
    hits, tots = [0, 1, 3, 0, 2, 5, 0, 1], [10] * 8
    a = cluster_bootstrap_ci(hits, tots, seed=7)
    b = cluster_bootstrap_ci(hits, tots, seed=7)
    c = cluster_bootstrap_ci(hits, tots, seed=8)
    assert a == b
    assert (a.lower, a.upper) != (c.lower, c.upper)
    assert a.estimate == pytest.approx(12 / 80)
    assert a.lower <= a.estimate <= a.upper
    assert a.n_resamples == 2000 and a.n_valid_draws == 2000 and a.n_empty_draws == 0
    assert a.n_tables_zero_hits == 3


def test_bootstrap_all_zero_hits():
    r = cluster_bootstrap_ci([0, 0, 0], [5, 5, 5], n_resamples=200)
    assert r.estimate == 0.0 and r.lower == 0.0 and r.upper == 0.0
    assert r.n_tables_zero_hits == 3


def test_bootstrap_empty_tables_skip_empty_draws():
    r = cluster_bootstrap_ci([0, 0, 2], [0, 0, 4], n_resamples=500, seed=1)
    assert r.n_tables_empty == 2
    assert r.n_empty_draws > 0
    assert r.n_valid_draws + r.n_empty_draws == 500
    assert r.estimate == 0.5 and r.lower == 0.5 and r.upper == 0.5


def test_bootstrap_degenerate_inputs():
    r = cluster_bootstrap_ci([], [], n_resamples=10)
    assert math.isnan(r.estimate) and r.n_valid_draws == 0
    r = cluster_bootstrap_ci([0, 0], [0, 0], n_resamples=10)
    assert math.isnan(r.estimate) and r.n_empty_draws == 10


@pytest.mark.parametrize("hits,tots", [([1], [1, 2]), ([3], [2]), ([-1], [2])])
def test_bootstrap_invalid(hits, tots):
    with pytest.raises(ValueError):
        cluster_bootstrap_ci(hits, tots)


def test_bootstrap_wider_than_naive_binomial_when_clustered():
    # all hits concentrated in a few tables: the cluster CI must be wider than
    # a binomial CI that wrongly treats features as independent
    hits = [10] * 3 + [0] * 27
    tots = [10] * 30
    boot = cluster_bootstrap_ci(hits, tots, seed=3)
    naive = clopper_pearson_ci(sum(hits), sum(tots))
    assert (boot.upper - boot.lower) > (naive.upper - naive.lower)


# ---------------------------------------------------------------- balanced accuracy
def test_balanced_accuracy_values():
    assert balanced_accuracy([0, 0, 1, 1], [0, 0, 1, 1]) == 1.0
    assert balanced_accuracy([0, 0, 1, 1], [1, 1, 0, 0]) == 0.0
    assert balanced_accuracy([0, 0, 0, 1], [1, 1, 1, 1]) == 0.5
    assert balanced_accuracy([0, 0, 0, 0, 1, 1], [0, 0, 0, 1, 1, 0]) == pytest.approx((0.75 + 0.5) / 2)
    assert balanced_accuracy([1, 1, 1], [1, 0, 1]) == pytest.approx(2 / 3)


def test_balanced_accuracy_invalid():
    with pytest.raises(ValueError):
        balanced_accuracy([], [])
    with pytest.raises(ValueError):
        balanced_accuracy([0, 1], [0])
    with pytest.raises(ValueError):
        balanced_accuracy([0, 2], [0, 1])


def test_trivial_baseline_margin():
    y = [0] * 10 + [1] * 10
    cand = [0] * 9 + [1] + [1] * 9 + [0]           # BA 0.9
    bases = {"always_1": [1] * 20, "always_0": [0] * 20,
             "half": [0] * 7 + [1] * 3 + [1] * 7 + [0] * 3}  # BA 0.7
    r = trivial_baseline_margin(y, cand, bases, margin=0.05)
    assert r.best_baseline == "half" and r.best_baseline_ba == pytest.approx(0.7)
    assert r.margin_observed == pytest.approx(0.2) and r.passes
    assert not trivial_baseline_margin(y, cand, bases, margin=0.25).passes
    assert trivial_baseline_margin(y, cand, bases, margin=0.2).passes  # boundary inclusive
    with pytest.raises(ValueError):
        trivial_baseline_margin(y, cand, {}, margin=0.05)


# ---------------------------------------------------------------- tautology
def test_tautology_constant_prediction_warns():
    with pytest.warns(TautologyWarning, match="software-correctness"):
        r = check_tautological_metric([0, 1, 1], [1, 1, 1], name="const")
    assert r.is_tautological and "degenerate_prediction" in r.flags


def test_tautology_algebraic_identity_warns():
    inputs = [{"planted": 1}, {"planted": 0}, {"planted": 1}]
    rule = lambda rows: [r["planted"] for r in rows]  # noqa: E731
    y = rule(inputs)
    with pytest.warns(TautologyWarning):
        r = check_tautological_metric(y, rule(inputs), label_rule=rule, rule_inputs=inputs)
    assert r.is_tautological and "algebraic_identity" in r.flags and r.value == 1.0


def test_tautology_not_flagged_for_honest_metric():
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        r = check_tautological_metric([0, 1, 0, 1], [0, 1, 1, 1])
    assert not r.is_tautological and r.flags == []


def test_perfect_agreement_alone_is_not_tautological():
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        r = check_tautological_metric([0, 1, 0, 1], [0, 1, 0, 1])
    assert not r.is_tautological and r.flags == ["perfect_agreement"]


def test_degenerate_truth_flag_and_warn_false():
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        r = check_tautological_metric([1, 1], [1, 1], warn=False)
    assert r.is_tautological and {"degenerate_prediction", "degenerate_truth"} <= set(r.flags)


def test_rule_that_disagrees_is_not_identity():
    inputs = np.array([1, 0, 1, 0])
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        r = check_tautological_metric([1, 0, 1, 0], [1, 0, 0, 0], label_rule=lambda x: x,
                                      rule_inputs=inputs)
    assert "algebraic_identity" not in r.flags
