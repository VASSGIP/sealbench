# Vignette: pre-registered trivial-baseline gating

Everything here is synthetic and generated on the fly; no external data are used.

| file | role in the protocol |
|---|---|
| `generate.py` | registered **generator**: 300 toy two-group tables (40 samples x 30 features), 100 per regime |
| `score.py` | registered **scorer**: a covariate-adjusted candidate detector plus four one-line trivial baselines; calls `guard()` first |
| `evaluate_gates.py` | registered **evaluator**: margins, Clopper-Pearson and cluster-bootstrap CIs, tautology checks |
| `gates.json` | frozen **thresholds** (hashed at `init`) |
| `run_vignette.py` | runs all five steps in a fresh temporary git repository |

## Regimes

* **exchangeable null**: group is independent of the covariate and of every feature.
* **confounded null**: group shifts a nuisance covariate (by 1.5 SD); the covariate
  loads on every feature (loadings 0.5 to 1.0); group has no direct effect.
* **signal**: group shifts 5 of 30 features by 1.2 noise SD; the covariate is
  independent of group.

## Detectors

* **candidate**: per-feature OLS `feature ~ 1 + group + covariate`, t-test on the
  group coefficient, Benjamini-Hochberg at q = 0.05; a table is called "signal"
  if any feature survives.
* **trivial baselines** (one line each): `always_signal`, `always_null`,
  `covariate_imbalance` (|corr(group, covariate)| > 0.3), `unadjusted_any`
  (any Welch t-test ignoring the covariate with p < 0.05 / 30).

## Gates (frozen in `gates.json`)

| gate | metric | rule |
|---|---|---|
| G1 | BA(candidate) - best baseline BA, signal + exchangeable null | >= 0.05 |
| G2 | same, signal + confounded null | >= 0.05 |
| G3 | Clopper-Pearson 95% upper bound, table-level false calls, exchangeable null | <= 0.15 |
| G4 | same, confounded null | <= 0.15 |
| G5 | cluster-bootstrap 95% upper bound, pooled feature-level false hits over both nulls | <= 0.01 |

Two tautology checks are reported and never gated: an "oracle" that applies the
label-defining rule (`algebraic_identity`, value 1.0 by construction) and the
constant `always_signal` baseline (`degenerate_prediction`, BA 0.5 by construction).
Both raise `TautologyWarning` during evaluation.

## Run

```bash
python examples/trivial_baseline_gate/run_vignette.py          # temp dir, cleaned up
python examples/trivial_baseline_gate/run_vignette.py --keep   # keep it to inspect seal/ and out/
```

## Verified output

From one run (numpy 2.5.5, scipy 1.18.1, Python 3.13), quoted verbatim:

```
[5/5] evaluated 300 IDs; overall_pass=True
  PASS    G1_beats_baselines_exchangeable: margin_exchangeable = 0.0800 (required >= 0.05)
  PASS    G2_beats_baselines_confounded: margin_confounded = 0.4600 (required >= 0.05)
  PASS    G3_table_false_calls_exchangeable: false_call_rate_exchangeable_upper = 0.1260 (required <= 0.15)
  PASS    G4_table_false_calls_confounded: false_call_rate_confounded_upper = 0.1389 (required <= 0.15)
  PASS    G5_feature_false_hits_nulls: feature_false_hit_rate_nulls_upper = 0.0038 (required <= 0.01)
```

```
signal+confounded: candidate BA = 0.9600; best trivial baseline = always_signal (BA 0.5000); margin = 0.4600 (required >= 0.05)
signal+exchangeable: candidate BA = 0.9650; best trivial baseline = unadjusted_any (BA 0.8850); margin = 0.0800 (required >= 0.05)
table-level calls, confounded: 7/100 = 0.0700 [CP 95% 0.0286, 0.1389]
table-level calls, exchangeable: 6/100 = 0.0600 [CP 95% 0.0223, 0.1260]
table-level calls, signal: 99/100 = 0.9900 [CP 95% 0.9455, 0.9997]
feature-level false_hits_on_nulls: 14/6000 = 0.00233 [cluster bootstrap 95% 0.00117, 0.00383; 2000 resamples, 187/200 tables with zero hits]
feature-level sensitivity_on_signal: 392/500 = 0.78400 [cluster bootstrap 95% 0.74000, 0.82800; 2000 resamples, 1/100 tables with zero hits]
tautology check oracle_label_rule_accuracy: tautological=True flags=['algebraic_identity', 'perfect_agreement'] value=1.0
tautology check always_signal_balanced_accuracy: tautological=True flags=['degenerate_prediction'] value=0.5
```

The run also shows a second `evaluate --unseal` being refused, both before and
after the local `seal/unsealed.json` marker is deleted (the git ref remains). Excerpt; the two ABORT lines are verbatim:

```
sealbench evaluate: ABORT [ProtocolOrderError] labels were already unsealed once; a second evaluation needs --allow-reevaluate and is recorded in provenance (found: ref refs/sealbench/unseal/df78aba168ff423fbb88c9c8dcdf0721c31577631f245df231b19eb6d7ee2c8f/0001; file seal/unsealed.json)
$ rm seal/unsealed.json
sealbench evaluate: ABORT [ProtocolOrderError] labels were already unsealed once; a second evaluation needs --allow-reevaluate and is recorded in provenance (found: ref refs/sealbench/unseal/df78aba168ff423fbb88c9c8dcdf0721c31577631f245df231b19eb6d7ee2c8f/0001)
```

`seal-labels` is called with `--generator-arg seed=20261127 --generator-arg n_per_regime=100`,
so both values are recorded in `sealed_labels.json`.

Read it honestly: the exchangeable-null margin (0.080) is only 0.03 above the
required 0.05, because the unadjusted baseline is already strong there (BA 0.885),
and both table-level false-call upper bounds sit near the 0.15 limit. Passing
these gates shows the protocol working on a toy problem whose generator,
detector and thresholds share one author; it is not evidence about any real
method.

The input hashes are deterministic for the fixed seed (20261127):
`manifest_sha256 = 92a2aeff3bd6b6e6b5c9c07efbe0e365e56cfd4a2f7cf0946bc04543e8809a81`,
`labels_sha256 = 7e629b294335b3e528bcb44852c9e3b3aa62f7f83c3a999c242393541844f599`,
`scores_sha256 = df78aba168ff423fbb88c9c8dcdf0721c31577631f245df231b19eb6d7ee2c8f`
(scores also matched under numpy 2.2.6 / scipy 1.15.3). Commit IDs differ on every run.
