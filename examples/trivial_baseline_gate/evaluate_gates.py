"""Registered evaluator for the vignette.

``sealbench evaluate --unseal`` calls :func:`evaluate` exactly once, after
every hash has been verified. It returns metrics (compared against the frozen
thresholds in ``gates.json``), a JSON report, and CSV tables.
"""

from __future__ import annotations

from sealbench.stats import (balanced_accuracy, check_tautological_metric,
                             clopper_pearson_ci, cluster_bootstrap_ci,
                             trivial_baseline_margin)

NULLS = ("exchangeable", "confounded")


def evaluate(labels: dict, scores: dict, params: dict) -> dict:
    margin = float(params["margin"])
    alpha = float(params["alpha"])
    n_res = int(params["n_resamples"])
    seed = int(params["bootstrap_seed"])
    ids = sorted(labels)
    baseline_names = sorted(scores[ids[0]]["baselines"])

    metrics: dict = {}
    report: dict = {"margins": {}, "table_level": {}, "feature_level": {},
                    "tautology_checks": []}
    ba_rows, regime_rows = [], []

    # -- trivial-baseline margin on signal + each null -------------------
    for null in NULLS:
        subset = [i for i in ids if labels[i]["regime"] in ("signal", null)]
        y = [labels[i]["has_signal"] for i in subset]
        cand = [scores[i]["candidate"]["call"] for i in subset]
        bases = {b: [scores[i]["baselines"][b] for i in subset] for b in baseline_names}
        res = trivial_baseline_margin(y, cand, bases, margin)
        metrics[f"margin_{null}"] = res.margin_observed
        metrics[f"candidate_ba_{null}"] = res.candidate_ba
        report["margins"][null] = res.to_dict()
        ba_rows.append({"eval_set": f"signal+{null}", "detector": "candidate",
                        "balanced_accuracy": round(res.candidate_ba, 6)})
        for b in baseline_names:
            ba_rows.append({"eval_set": f"signal+{null}", "detector": b,
                            "balanced_accuracy": round(res.baseline_ba[b], 6)})

    # -- table-level call rates with Clopper-Pearson CIs -----------------
    for regime in ("exchangeable", "confounded", "signal"):
        sub = [i for i in ids if labels[i]["regime"] == regime]
        k = sum(scores[i]["candidate"]["call"] for i in sub)
        ci = clopper_pearson_ci(k, len(sub), alpha)
        report["table_level"][regime] = ci.to_dict()
        regime_rows.append({"regime": regime, "n_tables": ci.n, "n_called_signal": ci.k,
                            "rate": round(ci.estimate, 6), "ci_lower": round(ci.lower, 6),
                            "ci_upper": round(ci.upper, 6)})
        if regime in NULLS:
            metrics[f"false_call_rate_{regime}"] = ci.estimate
            metrics[f"false_call_rate_{regime}_upper"] = ci.upper
        else:
            metrics["power_signal_tables"] = ci.estimate

    # -- feature-level rates with table-cluster bootstrap CIs ------------
    nulls = [i for i in ids if labels[i]["regime"] in NULLS]
    fh = cluster_bootstrap_ci([scores[i]["candidate"]["n_hits"] for i in nulls],
                              [scores[i]["n_features"] for i in nulls],
                              n_resamples=n_res, alpha=alpha, seed=seed)
    metrics["feature_false_hit_rate_nulls"] = fh.estimate
    metrics["feature_false_hit_rate_nulls_upper"] = fh.upper
    report["feature_level"]["false_hits_on_nulls"] = fh.to_dict()

    sig = [i for i in ids if labels[i]["regime"] == "signal"]
    tp = [len(set(scores[i]["candidate"]["hits"]) & set(labels[i]["true_features"])) for i in sig]
    nt = [len(labels[i]["true_features"]) for i in sig]
    sens = cluster_bootstrap_ci(tp, nt, n_resamples=n_res, alpha=alpha, seed=seed + 1)
    metrics["feature_sensitivity_signal"] = sens.estimate
    report["feature_level"]["sensitivity_on_signal"] = sens.to_dict()

    # -- tautology checks (reported, never gated) -------------------------
    # (a) "oracle" detector = the very rule that defined has_signal.
    def label_rule(rows):
        return [int(len(r["true_features"]) > 0) for r in rows]
    rows = [labels[i] for i in ids]
    y_all = [labels[i]["has_signal"] for i in ids]
    oracle = label_rule(rows)
    t1 = check_tautological_metric(y_all, oracle, name="oracle_label_rule_accuracy",
                                   label_rule=label_rule, rule_inputs=rows)
    # (b) a constant baseline: its balanced accuracy is 0.5 by construction.
    const = [scores[i]["baselines"]["always_signal"] for i in ids]
    t2 = check_tautological_metric(y_all, const, name="always_signal_balanced_accuracy")
    t2d = t2.to_dict()
    t2d["value"] = balanced_accuracy(y_all, const)
    report["tautology_checks"] = [t1.to_dict(), t2d]

    return {"metrics": metrics, "report": report,
            "tables": {"balanced_accuracy.csv": ba_rows, "table_level_rates.csv": regime_rows}}
