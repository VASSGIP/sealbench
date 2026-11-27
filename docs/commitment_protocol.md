# The commitment protocol

## The core idea: the seal is a commitment, not secrecy

Benchmarks go wrong quietly. A threshold is nudged after a first look, a
scorer bug is fixed only when it hurts, a few awkward tables are dropped, an
evaluation is rerun until it passes. None of this needs bad intent; it only
needs the result to be visible while the choices are still open.

`sealbench` does not try to hide anything. Labels sit on the same disk as the
scorer, locked with `chmod 000`, which any user with shell access can undo.
What it does is make every choice **irrevocable and checkable before the result
exists**:

1. each artefact that could be tuned is hashed with SHA-256;
2. the hash is committed to git;
3. the next step refuses to run until that commit exists and the tree is clean;
4. evaluation recomputes every hash and aborts on any mismatch.

So the question a reader asks is not "were the labels secret?" but "were the
hashes in the history before anyone could see the result?" Git answers it.

## Order of operations

```
 step 1  init          register generator, scorer, evaluator, gates.json
                        -> seal/protocol.json            (commit)
 step 2  generate       write datasets + labels.jsonl (gitignored)
         seal-labels    manifest = sorted [id, file, sha256]
                        labels_sha256 = sha256(labels.jsonl)
                        chmod 000 labels.jsonl
                        -> seal/manifest.json, seal/sealed_labels.json   (commit)
 step 3  guard/score    clean tree + sealed records committed at HEAD
                        + datasets unchanged + label file locked
                        -> blind per-table scores
 step 4  seal-scores    completeness: scored IDs == manifest IDs
                        labels still locked
                        -> seal/scores.jsonl, seal/sealed_scores.json    (commit)
         [log-deviation -> seal/deviations.jsonl, DEVIATIONS.md          (commit)]
 step 5  evaluate       clean (record) tree, every hash re-checked,
         --unseal       scored == sealed label == manifest IDs,
                        unlock -> read -> re-lock labels,
                        frozen gates applied once
                        -> summary.json, gates.csv, provenance.json
```

### Step 1: register (`init`)

The generator, scorer, evaluator and `gates.json` must already be committed and
the tree must be clean. `seal/protocol.json` stores each file's SHA-256, a
`protocol_hash` over that list and a `thresholds_sha256` over the parsed gates.
Every later step re-hashes these files; editing and committing a "small fix"
to the scorer or a threshold is detected as drift.

### Step 2: seal labels (`seal-labels`)

The manifest lists every dataset file, sorted by ID, with its SHA-256. The
labels file must contain exactly the manifest IDs (no missing, extra or
duplicate IDs) and must not be tracked by git. After hashing, the label file is
set to mode `000`.

### Step 3: pre-scoring guard (`guard`, `score`)

Scoring is allowed only if the tree is clean, `seal/sealed_labels.json` and the
manifest are committed and identical at HEAD, the datasets still match the
manifest, and the label file is locked. "Locked" is checked two ways:

* `stat.S_IMODE(st_mode) == 0`, explicitly, because root bypasses permission
  checks and would otherwise read a "locked" file without noticing;
* for non-root users, `os.access(path, R_OK)` must also be false.

A scorer can call `sealbench.protocol.guard(".")` itself, as the vignette
scorer does, so it refuses to run outside the protocol.

### Step 4: seal scores (`seal-scores`)

Per-table score files are aggregated into `seal/scores.jsonl`, sorted by ID
with canonical JSON (sorted keys, no whitespace), so the hash depends only on
the content. Missing, extra or duplicate IDs abort the step: there are no
silent drops. The labels must still be locked when the scores are sealed.

### Step 5: evaluate (`evaluate`, `verify`)

`evaluate` requires a clean tree, or a `--record-repo` that is a clean,
**detached** checkout (`git worktree add --detach`) of the commit being
evaluated. With a record repo, every seal file in the run directory must be
byte-identical to the record repo's committed copy, and the evaluator and gates
are loaded from the record repo.

Without `--unseal`, `evaluate` runs every check and stops without reading the
labels. With `--unseal` it:

1. re-checks all hashes and the 3-way ID equality (scores, sealed labels, manifest);
2. sets the label file to `0400`, reads it, and sets it back to `000` in a
   `finally` block;
3. checks the bytes against `labels_sha256`;
4. calls the registered evaluator once and applies the frozen gates;
5. writes `summary.json` (deterministic: no timestamps or commit IDs),
   `gates.csv`, any evaluator tables, and `provenance.json` (versions, every
   hash, commits, label lock state before and after, deviations, output hashes);
6. writes `seal/unsealed.json`. A second unseal is refused unless
   `--allow-reevaluate` is passed, and then it is recorded in provenance.

`verify` performs the same audit at any stage without modifying anything
(it never changes file modes) and, with `--outputs`, checks the output files
against `provenance.json`.

## Deviations

Real runs rarely go exactly to plan: a machine is rebuilt, a tool fails, a
step is delayed. `sealbench log-deviation -m "..."` appends a timestamped entry
(UTC, current HEAD, protocol stage, `pre-unseal` or `post-unseal`) to
`seal/deviations.jsonl` and regenerates `seal/DEVIATIONS.md`. The log must be
committed before evaluation (the clean-tree rule enforces this), and its hash
and entries are copied into `provenance.json`, so a reader sees what was
declared before the result was known.

## Trivial-baseline gates and tautology checks

Two habits make pre-registered gates more informative:

* **Beat trivial baselines, not just chance.** A detector should beat simple
  one-line rules (always positive, always negative, a nuisance-covariate rule,
  an unadjusted test) by a locked balanced-accuracy margin, on more than one
  kind of null. `trivial_baseline_margin` reports the best baseline and the
  observed margin.
* **Flag metrics that are true by construction.** If a detector applies the
  same rule that planted the ground truth, its sensitivity is 1.0 by definition;
  a constant prediction always has balanced accuracy 0.5.
  `check_tautological_metric` raises a `TautologyWarning` so such numbers are
  reported as software-correctness checks, never as empirical results.

## Threat model and limits

| risk | covered? |
|---|---|
| threshold or scorer changed after a first look | yes: hash drift aborts |
| tables silently dropped or duplicated | yes: 3-way ID equality |
| scorer reads labels by accident | yes for non-root: `chmod 000` + guard; root: mode-bit check only |
| datasets altered after labels were sealed | yes: manifest re-hashed |
| repeated unsealing until a pass | refused; an override is recorded in provenance |
| deliberate local history rewrite | no: publish or share the sealing commit hashes before unsealing |
| a wrong scorer or a badly chosen threshold | no: sealbench guarantees *when* choices were fixed, not that they were good |
