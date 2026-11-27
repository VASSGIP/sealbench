# sealbench

[![CI](https://github.com/<github-username>/sealbench/actions/workflows/ci.yml/badge.svg)](https://github.com/<github-username>/sealbench/actions/workflows/ci.yml)

**A git-backed commitment protocol for pre-registered benchmark evaluation.**

> **The seal is a commitment, not secrecy.**
> Locking the label file (`chmod 000`) does not make the labels secret: anyone
> with shell access can unlock it. What makes the result trustworthy is that the
> SHA-256 hashes of the generator, scorer, evaluator, thresholds, labels and
> scores are **committed to git before the next step can run**. After that,
> changing any of them is visible as a hash mismatch, and `sealbench` refuses to
> evaluate.

`sealbench` is a small Python package and CLI (dependencies: `numpy`, `scipy`)
that enforces a strict five-step order, aborts on a dirty git tree, refuses to
score while labels are readable, checks that every sealed ID was scored exactly
once, and ships the statistical helpers a pre-registered gate usually needs.

## The five steps

| step | command | what it commits | aborts if |
|---|---|---|---|
| 1 | `sealbench init` | `seal/protocol.json`: SHA-256 of generator, scorer, evaluator and `gates.json` (frozen thresholds) | tree dirty; any registered file not committed; invalid `gates.json` |
| 2 | `sealbench seal-labels` | `seal/manifest.json` (sorted IDs + per-file SHA-256) and `seal/sealed_labels.json` (labels hash); labels set to `chmod 000` | tree dirty; protocol drifted; labels tracked by git; label IDs != dataset IDs |
| 3 | `sealbench guard` / `sealbench score` | nothing (pre-scoring check, then runs the registered scorer) | sealed labels not committed at HEAD; datasets changed; **label file readable** |
| 4 | `sealbench seal-scores` | `seal/scores.jsonl` (sorted, canonical) and `seal/sealed_scores.json` | missing / extra / duplicate scored IDs; labels readable |
| 5 | `sealbench evaluate --unseal` | git ref `refs/sealbench/unseal/<scores_sha256>/NNNN` (written before labels are read); outputs `summary.json`, `gates.csv`, `provenance.json` (+ evaluator tables) | any hash drift; scored IDs != sealed label IDs != manifest IDs; already unsealed once |

The unseal is recorded as a git ref rather than a working-tree file, so it does
not dirty the run repo or the record checkout, and deleting the convenience copy
`seal/unsealed.json` cannot make a second unseal look like the first: it is
still refused without `--allow-reevaluate`, and with it `provenance.json` says
`"reevaluation": true`. Push the refs (`git push origin 'refs/sealbench/*'`) to
share the record.

`sealbench verify` audits a run at any stage without changing anything, and
`sealbench log-deviation` appends timestamped entries to `seal/deviations.jsonl`
and `seal/DEVIATIONS.md`. Pre-unseal deviations are hashed into `provenance.json`.

The full design and threat model are in [`docs/commitment_protocol.md`](docs/commitment_protocol.md).

## Install

```bash
git clone https://github.com/<github-username>/sealbench
cd sealbench
python -m venv .venv && . .venv/bin/activate
pip install -e ".[test]"
pytest -v
```

Python 3.10 to 3.13.

## Quickstart

In a git repository that contains your generator, scorer, evaluator and
`gates.json`, with the data directory gitignored:

```bash
sealbench init --generator generate.py --scorer score.py \
               --evaluator evaluate_gates.py --gates gates.json --commit
python generate.py --out data                     # writes data/tables/*.json + data/labels.jsonl
sealbench seal-labels --datasets data/tables --labels data/labels.jsonl \
                      --generator-arg seed=20261127 --commit
sealbench score --out data/scores                 # guard, then the registered scorer, blind
sealbench seal-scores --scores-dir data/scores --commit
git worktree add --detach ../record HEAD          # clean, detached record checkout
sealbench verify   --record-repo ../record
sealbench evaluate --record-repo ../record --out ../out            # dry run: labels not read
sealbench evaluate --record-repo ../record --out ../out --unseal   # once
sealbench verify   --record-repo ../record --outputs ../out
```

### What the files must look like

* **Datasets**: one file per table in a directory; the ID is the file stem.
* **Labels**: `labels.jsonl`, one JSON object per line with a string `"id"`.
  Keep it out of git (gitignore it): only its hash is committed.
* **Scores**: one `*.json` file per table, each an object with a string `"id"`.
* **Evaluator**: a Python file defining
  `evaluate(labels, scores, params) -> {"metrics": {...}, "report": {...}, "tables": {"name.csv": [rows]}}`.
  `labels` and `scores` are dicts keyed by ID; `params` comes from `gates.json`.
* **`gates.json`**:

```json
{
  "schema": "sealbench.gates/v1",
  "params": {"margin": 0.05},
  "gates": [
    {"name": "G1", "metric": "margin_exchangeable", "op": ">=", "threshold": 0.05}
  ]
}
```

A gate whose metric is missing or not a finite number fails (`MISSING` /
`INVALID`): gates fail closed.

## CLI reference

```
sealbench [--repo DIR] [--json] <command>

  init           --generator F --scorer F --evaluator F --gates F [--commit]
  seal-labels    --datasets DIR --labels FILE [--generator-arg KEY=VALUE ...] [--commit]
  guard
  score          --out DIR [-- scorer args...]
  seal-scores    --scores-dir DIR [--commit]
  log-deviation  -m MESSAGE [--category C] [--commit]
  verify         [--record-repo DIR] [--outputs DIR]
  evaluate       --out DIR [--record-repo DIR] [--unseal] [--allow-reevaluate]
```

Exit status is `0` on success and `2` when the protocol aborts (the error type
and reason are printed; with `--json` they are also written as JSON). A gate
that fails is a result, not an error: `evaluate` still exits `0` and reports
`overall_pass=False`.

## Statistical helpers (`sealbench.stats`)

| function | use |
|---|---|
| `clopper_pearson_ci(k, n, alpha=0.05)` | exact binomial CI for a **table-level** rate; `k=0` gives lower 0, `k=n` gives upper 1, `n=0` gives NaN with `[0, 1]` |
| `cluster_bootstrap_ci(table_hits, table_totals, n_resamples=2000, alpha=0.05, seed=0)` | percentile CI for a **pooled feature-level** rate, resampling whole tables; reports `n_tables_zero_hits`, skips draws with an empty denominator (`n_empty_draws`); deterministic per seed |
| `balanced_accuracy(y_true, y_pred)` | mean per-class recall; any constant prediction scores 0.5 |
| `trivial_baseline_margin(y_true, candidate, baselines, margin)` | `BA(candidate) - max BA(baseline)` and whether it clears the locked margin |
| `check_tautological_metric(y_true, y_pred, label_rule=..., rule_inputs=...)` | flags constant predictions and algebraic identities (the detector *is* the rule that defined the labels) with a `TautologyWarning`, so the value is reported as a software-correctness check, not an empirical claim |

Features inside one table are not independent, so a feature-level rate gets a
table-cluster bootstrap rather than a binomial CI that treats every feature as
its own trial.

## Worked vignette: trivial-baseline gating on synthetic data

[`examples/trivial_baseline_gate/`](examples/trivial_baseline_gate/) runs all
five steps in a fresh temporary git repository on 100% synthetic toy data
(300 tables: 100 exchangeable-null, 100 covariate-confounded-null, 100 signal).
A covariate-adjusted toy detector has to beat four one-line baselines
(`always_signal`, `always_null`, `covariate_imbalance`, `unadjusted_any`) by a
locked balanced-accuracy margin of 0.05 on both nulls.

```bash
python examples/trivial_baseline_gate/run_vignette.py
```

Output of that command (numpy 2.5.5, scipy 1.18.1, Python 3.13), quoted verbatim:

```
overall_pass = True  (n_ids = 300)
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

How to read this honestly:

* **The margin on the exchangeable null is thin.** The unadjusted one-line
  baseline reaches BA 0.885, so the candidate clears the 0.05 margin by only
  0.03 (0.080 observed). Both table-level false-call upper bounds (0.126 and
  0.139) are close to the 0.15 limit.
* The large margin on the confounded null (0.46) comes mostly from the
  `unadjusted_any` baseline firing on confounded nulls, which is what the
  confounded null was designed to expose.
* All five gates pass, but **this is a demonstration of the mechanism, not
  evidence about any real method or data**: one author wrote the generator,
  the detector and the thresholds.
* The two tautology checks are reported and never gated. An "oracle" that
  applies the label-defining rule scores 1.0 by construction, and a constant
  baseline scores BA 0.5 by construction.
* `summary.json` and `gates.csv` are byte-identical across reruns with the
  same numpy/scipy versions (checked by the test suite). With numpy 2.2.6 and
  scipy 1.15.3 the scores were byte-identical, but one Clopper-Pearson bound in
  `summary.json` differed in the 17th significant digit, so its hash differed.

## Limitations

* `chmod 000` stops accidental reads by the scorer, not a determined user, and
  root ignores permissions (the check therefore also inspects the mode bits
  directly). The protection is the committed hash, not the lock.
* Git history can be rewritten locally. A commitment is strongest once the
  sealing commits are pushed somewhere others can see, or their hashes are
  shared, before unsealing.
* `--seed` is a pre-seal generator argument: it is fixed at `seal-labels`
  (the manifest hashes the generated files, and `--generator-arg seed=...`
  records it in `sealed_labels.json`), not chosen by `sealbench`.
* The unseal ref can be deleted on purpose with `git update-ref -d`, like any
  local history edit; push or share it to make it binding.
* `sealbench` checks that the registered files did not change; it cannot check
  that they are correct or that the thresholds are sensible.

## License and citation

MIT, see [`LICENSE`](LICENSE). Citation metadata is in [`CITATION.cff`](CITATION.cff).
