"""Five-step protocol: happy path and every abort mode."""

from __future__ import annotations

import hashlib
import json
import os
import stat
from pathlib import Path

import pytest

from sealbench import protocol
from sealbench.errors import (CompletenessError, DirtyTreeError, HashMismatchError,
                              LabelsReadableError, ProtocolOrderError, SealError)

from conftest import (IDS, commit_all, do_init, do_seal_labels, git, labels_path,
                      make_data, write_scores)


def snapshot(root: Path) -> dict:
    out = {}
    for p in sorted(root.rglob("*")):
        if ".git" in p.parts or not p.is_file():
            continue
        mode = stat.S_IMODE(p.stat().st_mode)
        if mode & 0o400:
            digest = hashlib.sha256(p.read_bytes()).hexdigest()
        else:
            digest = "locked"
        out[str(p.relative_to(root))] = (mode, digest)
    return out


# ---------------------------------------------------------------- step 1
def test_init_registers_hashes(repo):
    r = do_init(repo)
    assert set(r["files"]) == {"generator", "scorer", "evaluator", "gates"}
    assert r["files"]["scorer"]["sha256"] == hashlib.sha256((repo / "scorer.py").read_bytes()).hexdigest()
    assert len(r["protocol_hash"]) == 64
    assert git(repo, "status", "--porcelain") == ""
    assert git(repo, "show", "HEAD:seal/protocol.json")


def test_init_aborts_on_untracked_file(repo):
    (repo / "notes.txt").write_text("x")
    with pytest.raises(DirtyTreeError):
        do_init(repo)


def test_init_aborts_on_modified_file(repo):
    (repo / "scorer.py").write_text("# changed\n")
    with pytest.raises(DirtyTreeError):
        do_init(repo)


def test_init_requires_committed_files(repo):
    (repo / "data").mkdir()
    (repo / "data" / "late.py").write_text("x = 1\n")  # ignored, so tree stays clean
    with pytest.raises(ProtocolOrderError):
        protocol.init(repo, str(repo / "data" / "late.py"), str(repo / "scorer.py"),
                      str(repo / "evaluator.py"), str(repo / "gates.json"))


def test_init_twice_aborts(repo):
    do_init(repo)
    with pytest.raises(ProtocolOrderError):
        do_init(repo)


def test_init_rejects_invalid_gates(repo):
    (repo / "gates.json").write_text(json.dumps({"schema": "sealbench.gates/v1", "gates": [
        {"name": "x", "metric": "m", "op": "~", "threshold": 1}]}))
    commit_all(repo)
    with pytest.raises(SealError, match="unknown op"):
        do_init(repo)


def test_init_without_commit_blocks_next_step(repo):
    do_init(repo, commit=False)
    make_data(repo)
    with pytest.raises(DirtyTreeError):
        do_seal_labels(repo)


# ---------------------------------------------------------------- step 2
def test_seal_labels_before_init(repo):
    make_data(repo)
    with pytest.raises(ProtocolOrderError):
        do_seal_labels(repo)


def test_seal_labels_locks_and_hashes(repo):
    do_init(repo)
    make_data(repo)
    raw = labels_path(repo).read_bytes()
    r = do_seal_labels(repo)
    assert r["labels_sha256"] == hashlib.sha256(raw).hexdigest()
    assert r["n_ids"] == len(IDS)
    assert stat.S_IMODE(labels_path(repo).stat().st_mode) == 0
    if os.geteuid() != 0:
        assert not os.access(labels_path(repo), os.R_OK)
    manifest = json.loads((repo / "seal" / "manifest.json").read_text())
    assert [e["id"] for e in manifest["entries"]] == sorted(IDS)
    assert r["manifest_sha256"] == hashlib.sha256((repo / "seal" / "manifest.json").read_bytes()).hexdigest()
    assert git(repo, "status", "--porcelain") == ""


def test_seal_labels_scorer_drift(repo):
    do_init(repo)
    (repo / "scorer.py").write_text("# tuned after registration\n")
    commit_all(repo, "tweak scorer")
    make_data(repo)
    with pytest.raises(HashMismatchError, match="scorer"):
        do_seal_labels(repo)


def test_seal_labels_refuses_tracked_labels(repo):
    do_init(repo)
    make_data(repo)
    git(repo, "add", "-f", "data/labels.jsonl")
    git(repo, "commit", "-q", "-m", "oops")
    with pytest.raises(SealError, match="tracked"):
        do_seal_labels(repo)


@pytest.mark.parametrize("label_ids,match", [
    (IDS[:-1], "missing"),
    (IDS + ["zzz"], "not in manifest"),
    (IDS + [IDS[0]], "duplicate"),
])
def test_seal_labels_completeness(repo, label_ids, match):
    do_init(repo)
    make_data(repo, label_ids=label_ids)
    with pytest.raises(CompletenessError, match=match):
        do_seal_labels(repo)


def test_duplicate_dataset_stem(repo):
    do_init(repo)
    make_data(repo)
    (repo / "data" / "tables" / f"{IDS[0]}.txt").write_text("dup")
    with pytest.raises(CompletenessError, match="duplicate dataset ID"):
        do_seal_labels(repo)


# ---------------------------------------------------------------- step 3
def test_guard_ok(labelled):
    g = protocol.guard(labelled)
    assert g["ok"] and g["labels_lock"]["locked"] and g["n_ids"] == len(IDS)


def test_guard_refuses_readable_labels(labelled):
    os.chmod(labels_path(labelled), 0o644)
    with pytest.raises(LabelsReadableError):
        protocol.guard(labelled)


def test_guard_refuses_partially_readable_labels(labelled):
    os.chmod(labels_path(labelled), 0o004)  # any non-zero mode counts as unlocked
    with pytest.raises(LabelsReadableError):
        protocol.guard(labelled)


def test_guard_requires_committed_seal(repo):
    do_init(repo)
    make_data(repo)
    do_seal_labels(repo, commit=False)
    with pytest.raises(DirtyTreeError):
        protocol.guard(repo)


def test_guard_detects_dataset_change(labelled):
    (labelled / "data" / "tables" / f"{IDS[0]}.json").write_text('{"id":"a01","value":99}')
    with pytest.raises(HashMismatchError, match="datasets"):
        protocol.guard(labelled)


def test_guard_detects_committed_seal_tamper(labelled):
    p = labelled / "seal" / "sealed_labels.json"
    doc = json.loads(p.read_text())
    doc["labels_sha256"] = "0" * 64
    p.write_text(json.dumps(doc))
    commit_all(labelled, "tamper")
    # guard itself only checks the record is committed; tamper surfaces at unseal
    protocol.guard(labelled)
    write_scores(labelled)
    protocol.seal_scores(labelled, str(labelled / "data" / "scores"), commit=True)
    with pytest.raises(HashMismatchError, match="labels_sha256"):
        protocol.evaluate(labelled, str(labelled.parent / "out"), unseal=True)
    assert protocol.label_lock_status(labels_path(labelled))["locked"]


def test_lock_status_simulated_root(labelled, monkeypatch):
    monkeypatch.setattr(os, "geteuid", lambda: 0)
    st = protocol.label_lock_status(labels_path(labelled))
    assert st["locked"] and st["root"] and st["os_access_readable"] is None
    os.chmod(labels_path(labelled), 0o600)
    assert not protocol.label_lock_status(labels_path(labelled))["locked"]


def test_score_command_runs_registered_scorer(repo):
    (repo / "scorer.py").write_text(
        "import argparse, json\nfrom pathlib import Path\n"
        "ap = argparse.ArgumentParser(); ap.add_argument('--datasets'); ap.add_argument('--out')\n"
        "a = ap.parse_args()\n"
        "for f in sorted(Path(a.datasets).glob('*.json')):\n"
        "    t = json.loads(f.read_text())\n"
        "    (Path(a.out) / f.name).write_text(json.dumps({'id': t['id'], 'pred': int(t['value'] > 0)}))\n")
    commit_all(repo, "real scorer")
    do_init(repo)
    make_data(repo)
    do_seal_labels(repo)
    protocol.score(repo, str(repo / "data" / "scores"))
    assert len(list((repo / "data" / "scores").glob("*.json"))) == len(IDS)
    os.chmod(labels_path(repo), 0o644)
    with pytest.raises(LabelsReadableError):
        protocol.score(repo, str(repo / "data" / "scores2"))


# ---------------------------------------------------------------- step 4
def test_seal_scores_happy(labelled):
    r = protocol.seal_scores(labelled, str(write_scores(labelled)), commit=True)
    data = (labelled / "seal" / "scores.jsonl").read_bytes()
    assert r["scores_sha256"] == hashlib.sha256(data).hexdigest()
    ids = [json.loads(ln)["id"] for ln in data.decode().splitlines()]
    assert ids == sorted(IDS)
    assert git(labelled, "status", "--porcelain") == ""


def test_seal_scores_deterministic(labelled, tmp_path):
    d1 = write_scores(labelled, name="s1")
    d2 = write_scores(labelled, ids=list(reversed(IDS)), name="s2")
    rows1 = protocol.aggregate_scores(d1)
    rows2 = protocol.aggregate_scores(d2)
    assert [r["id"] for r in rows1] == [r["id"] for r in rows2] == sorted(IDS)


@pytest.mark.parametrize("ids,match", [
    (IDS[1:], "missing"),
    (IDS + ["zzz"], "not in manifest"),
])
def test_seal_scores_completeness(labelled, ids, match):
    with pytest.raises(CompletenessError, match=match):
        protocol.seal_scores(labelled, str(write_scores(labelled, ids=ids)))
    assert not (labelled / "seal" / "sealed_scores.json").exists()


def test_seal_scores_duplicate_ids(labelled):
    with pytest.raises(CompletenessError, match="duplicate"):
        protocol.seal_scores(labelled, str(write_scores(labelled, ids=IDS + [IDS[2]])))


def test_seal_scores_refuses_readable_labels(labelled):
    d = write_scores(labelled)
    os.chmod(labels_path(labelled), 0o400)
    with pytest.raises(LabelsReadableError):
        protocol.seal_scores(labelled, str(d))


def test_seal_scores_twice(sealed):
    with pytest.raises(ProtocolOrderError):
        protocol.seal_scores(sealed, str(sealed / "data" / "scores"))


def test_seal_scores_before_labels(repo):
    do_init(repo)
    with pytest.raises(ProtocolOrderError):
        protocol.seal_scores(repo, str(write_scores(repo)))


# ---------------------------------------------------------------- step 5
def test_evaluate_dry_run_does_not_read_labels(sealed, tmp_path):
    r = protocol.evaluate(sealed, str(tmp_path / "out"))
    assert r["unsealed"] is False
    assert not (tmp_path / "out").exists() or not any((tmp_path / "out").iterdir())
    assert not (sealed / "seal" / "unsealed.json").exists()


def test_evaluate_unseal_happy(sealed, tmp_path):
    out = tmp_path / "out"
    r = protocol.evaluate(sealed, str(out), unseal=True)
    s = r["summary"]
    assert s["overall_pass"] is True
    assert s["metrics"]["accuracy"] == 1.0
    assert s["gates"][0]["status"] == "PASS"
    for name in ("summary.json", "gates.csv", "provenance.json", "per_id.csv"):
        assert (out / name).is_file()
    prov = json.loads((out / "provenance.json").read_text())
    assert prov["labels_lock_after_unseal"]["locked"] is True
    assert prov["outputs"]["summary.json"] == hashlib.sha256((out / "summary.json").read_bytes()).hexdigest()
    assert protocol.label_lock_status(labels_path(sealed))["locked"]
    # the unseal marker must be committed before the tree is clean again
    with pytest.raises(DirtyTreeError):
        protocol.verify(sealed, outputs=str(out))
    commit_all(sealed, "record unseal")
    assert protocol.verify(sealed, outputs=str(out))["stage"] == "5-unsealed"


def test_evaluate_requires_clean_tree(sealed, tmp_path):
    (sealed / "stray.txt").write_text("x")
    with pytest.raises(DirtyTreeError):
        protocol.evaluate(sealed, str(tmp_path / "out"), unseal=True)


def test_evaluate_before_scores(labelled, tmp_path):
    with pytest.raises(ProtocolOrderError):
        protocol.evaluate(labelled, str(tmp_path / "out"), unseal=True)


def test_evaluate_threshold_tamper(sealed, tmp_path):
    g = json.loads((sealed / "gates.json").read_text())
    g["gates"][0]["threshold"] = 0.0
    (sealed / "gates.json").write_text(json.dumps(g))
    commit_all(sealed, "loosen threshold")
    with pytest.raises(HashMismatchError, match="gates"):
        protocol.evaluate(sealed, str(tmp_path / "out"), unseal=True)


def test_evaluate_evaluator_tamper(sealed, tmp_path):
    with open(sealed / "evaluator.py", "a") as fh:
        fh.write("\n# tweak\n")
    commit_all(sealed, "tweak evaluator")
    with pytest.raises(HashMismatchError, match="evaluator"):
        protocol.evaluate(sealed, str(tmp_path / "out"), unseal=True)


def test_evaluate_scores_tamper(sealed, tmp_path):
    p = sealed / "seal" / "scores.jsonl"
    lines = p.read_text().splitlines()
    lines[0] = lines[0].replace('"pred":1', '"pred":0')
    p.write_text("\n".join(lines) + "\n")
    commit_all(sealed, "edit scores")
    with pytest.raises(HashMismatchError, match="scores"):
        protocol.evaluate(sealed, str(tmp_path / "out"), unseal=True)


def test_evaluate_scores_silent_drop(sealed, tmp_path):
    """Drop one scored ID and re-hash consistently: the 3-way check must still abort."""
    p = sealed / "seal" / "scores.jsonl"
    data = "".join(p.read_text().splitlines(keepends=True)[1:])
    p.write_text(data)
    ss = sealed / "seal" / "sealed_scores.json"
    doc = json.loads(ss.read_text())
    doc["scores_sha256"] = hashlib.sha256(data.encode()).hexdigest()
    ss.write_text(json.dumps(doc))
    commit_all(sealed, "drop a row")
    with pytest.raises(CompletenessError):
        protocol.evaluate(sealed, str(tmp_path / "out"), unseal=True)


def test_evaluate_labels_content_tamper(sealed, tmp_path):
    lp = labels_path(sealed)
    os.chmod(lp, 0o600)
    lp.write_text(lp.read_text().replace('"y": 1', '"y": 0', 1))
    os.chmod(lp, 0)
    with pytest.raises(HashMismatchError, match="labels_sha256"):
        protocol.evaluate(sealed, str(tmp_path / "out"), unseal=True)
    assert protocol.label_lock_status(lp)["locked"]


def test_evaluate_refuses_readable_labels(sealed, tmp_path):
    os.chmod(labels_path(sealed), 0o444)
    with pytest.raises(LabelsReadableError):
        protocol.evaluate(sealed, str(tmp_path / "out"), unseal=True)


def test_evaluate_out_not_empty(sealed, tmp_path):
    out = tmp_path / "out"
    out.mkdir()
    (out / "old.txt").write_text("x")
    with pytest.raises(SealError, match="empty"):
        protocol.evaluate(sealed, str(out), unseal=True)


def test_second_unseal_refused_then_allowed(sealed, tmp_path):
    protocol.evaluate(sealed, str(tmp_path / "o1"), unseal=True)
    commit_all(sealed, "record unseal")
    with pytest.raises(ProtocolOrderError, match="already unsealed"):
        protocol.evaluate(sealed, str(tmp_path / "o2"), unseal=True)
    r = protocol.evaluate(sealed, str(tmp_path / "o3"), unseal=True, allow_reevaluate=True)
    assert r["provenance"]["reevaluation"] is True
    assert [p["evaluation_count"] for p in r["provenance"]["previous_unseals"]] == [1]
    assert r["provenance"]["unseal_ref"].endswith("/0002")
    assert (tmp_path / "o1" / "summary.json").read_bytes() == (tmp_path / "o3" / "summary.json").read_bytes()


def test_missing_metric_fails_closed(sealed, tmp_path):
    # a gate on a metric the evaluator never returns cannot be added after init
    # without hash drift, so test apply_gates directly
    from sealbench.gates import apply_gates
    rows = apply_gates({"gates": [{"name": "g", "metric": "nope", "op": ">=", "threshold": 0}]},
                       {"accuracy": 1.0})
    assert rows[0]["status"] == "MISSING" and rows[0]["passed"] is False
    rows = apply_gates({"gates": [{"name": "g", "metric": "a", "op": ">=", "threshold": 0}]},
                       {"a": float("nan")})
    assert rows[0]["status"] == "INVALID" and rows[0]["passed"] is False


# ---------------------------------------------------------------- record repo
def make_record(repo: Path, dest: Path, ref: str = "HEAD") -> Path:
    git(repo, "worktree", "add", "-q", "--detach", str(dest), ref)
    return dest


def test_record_repo_happy(sealed, tmp_path):
    rec = make_record(sealed, tmp_path / "record")
    (sealed / "scratch.txt").write_text("run tree may be dirty when a record repo is used")
    r = protocol.evaluate(sealed, str(tmp_path / "out"), record_repo=str(rec), unseal=True)
    assert r["provenance"]["record_repo"] == {"used": True, "detached": True}
    assert git(rec, "status", "--porcelain") == ""


def test_record_repo_must_be_detached(sealed, tmp_path):
    git(sealed, "worktree", "add", "-q", "-b", "side", str(tmp_path / "rec"), "HEAD")
    with pytest.raises(SealError, match="detached"):
        protocol.evaluate(sealed, str(tmp_path / "out"), record_repo=str(tmp_path / "rec"))


def test_record_repo_stale(labelled, tmp_path):
    rec = make_record(labelled, tmp_path / "record")  # before scores were sealed
    protocol.seal_scores(labelled, str(write_scores(labelled)), commit=True)
    with pytest.raises(ProtocolOrderError, match="record repo"):
        protocol.evaluate(labelled, str(tmp_path / "out"), record_repo=str(rec), unseal=True)


def test_record_repo_dirty(sealed, tmp_path):
    rec = make_record(sealed, tmp_path / "record")
    (rec / "x.txt").write_text("x")
    with pytest.raises(DirtyTreeError):
        protocol.verify(sealed, record_repo=str(rec))


# ---------------------------------------------------------------- verify
@pytest.mark.parametrize("stage", ["registered", "labelled", "sealed"])
def test_verify_in_progress_is_read_only(repo, stage):
    do_init(repo)
    if stage in ("labelled", "sealed"):
        make_data(repo)
        do_seal_labels(repo)
    if stage == "sealed":
        protocol.seal_scores(repo, str(write_scores(repo)), commit=True)
    before = snapshot(repo)
    head = git(repo, "rev-parse", "HEAD")
    r = protocol.verify(repo)
    assert r["stage"].startswith({"registered": "1", "labelled": "2", "sealed": "4"}[stage])
    assert snapshot(repo) == before
    assert git(repo, "rev-parse", "HEAD") == head


def test_verify_outputs(sealed, tmp_path):
    rec = make_record(sealed, tmp_path / "record")
    out = tmp_path / "out"
    protocol.evaluate(sealed, str(out), record_repo=str(rec), unseal=True)
    r = protocol.verify(sealed, record_repo=str(rec), outputs=str(out))
    assert r["stage"] == "5-unsealed"
    (out / "gates.csv").write_text("edited\n")
    with pytest.raises(HashMismatchError, match="gates.csv"):
        protocol.verify(sealed, record_repo=str(rec), outputs=str(out))


# ---------------------------------------------------------------- deviations
def test_deviation_pre_and_post_unseal(sealed, tmp_path):
    e = protocol.log_deviation(sealed, "scorer machine was rebuilt", "environment", commit=True)
    assert e["phase"] == "pre-unseal"
    md = (sealed / "seal" / "DEVIATIONS.md").read_text()
    assert "scorer machine was rebuilt" in md
    r = protocol.evaluate(sealed, str(tmp_path / "out"), unseal=True)
    dev = r["provenance"]["deviations"]
    assert dev["n_pre_unseal"] == 1
    assert dev["sha256"] == hashlib.sha256((sealed / "seal" / "deviations.jsonl").read_bytes()).hexdigest()
    assert r["summary"]["deviations_pre_unseal"] == 1
    e2 = protocol.log_deviation(sealed, "typo found in docs after unseal")
    assert e2["phase"] == "post-unseal"


def test_uncommitted_deviation_blocks_evaluate(sealed, tmp_path):
    protocol.log_deviation(sealed, "not committed yet")
    with pytest.raises(DirtyTreeError):
        protocol.evaluate(sealed, str(tmp_path / "out"), unseal=True)


def test_empty_deviation_rejected(sealed):
    with pytest.raises(SealError):
        protocol.log_deviation(sealed, "   ")


# ---------------------------------------------------------------- unseal persistence
def unseal_refs(repo: Path) -> list[str]:
    out = git(repo, "for-each-ref", "--format=%(refname)", protocol.UNSEAL_REF_PREFIX)
    return [ln for ln in out.splitlines() if ln]


def test_deleted_unseal_marker_cannot_reset_first_unseal(sealed, tmp_path):
    """Deleting the untracked seal/unsealed.json must not make a second unseal look like a first."""
    first = protocol.evaluate(sealed, str(tmp_path / "o1"), unseal=True)
    assert first["provenance"]["reevaluation"] is False
    marker = sealed / "seal" / "unsealed.json"
    assert marker.is_file() and not git(sealed, "ls-files", "seal/unsealed.json")
    marker.unlink()
    assert git(sealed, "status", "--porcelain") == ""

    with pytest.raises(ProtocolOrderError, match="already unsealed"):
        protocol.evaluate(sealed, str(tmp_path / "o2"), unseal=True)
    assert not (tmp_path / "o2").exists()

    again = protocol.evaluate(sealed, str(tmp_path / "o3"), unseal=True, allow_reevaluate=True)
    prov = json.loads((tmp_path / "o3" / "provenance.json").read_text())
    assert prov["reevaluation"] is True and again["provenance"]["reevaluation"] is True
    assert prov["previous_unseals"][0]["evaluation_count"] == 1
    assert any(s.startswith("ref refs/sealbench/unseal/") for s in prov["previous_unseals"][0]["sources"])
    assert len(unseal_refs(sealed)) == 2


def test_unseal_ref_written_before_labels_are_read(sealed, tmp_path):
    lp = labels_path(sealed)
    os.chmod(lp, 0o600)
    lp.write_text(lp.read_text().replace('"y": 1', '"y": 0', 1))
    os.chmod(lp, 0)
    with pytest.raises(HashMismatchError):
        protocol.evaluate(sealed, str(tmp_path / "o1"), unseal=True)
    refs = unseal_refs(sealed)
    assert len(refs) == 1
    rec = json.loads(git(sealed, "cat-file", "-p", refs[0]))
    assert rec["status"] == "started"  # the crashed attempt still counts
    with pytest.raises(ProtocolOrderError):
        protocol.evaluate(sealed, str(tmp_path / "o2"), unseal=True)


def test_unseal_marker_worktree_record_repo_stays_clean(sealed, tmp_path):
    rec = make_record(sealed, tmp_path / "record")
    protocol.evaluate(sealed, str(tmp_path / "o1"), record_repo=str(rec), unseal=True)
    assert git(rec, "status", "--porcelain") == ""
    assert unseal_refs(rec) == unseal_refs(sealed) and len(unseal_refs(rec)) == 1
    (sealed / "seal" / "unsealed.json").unlink()
    assert protocol.verify(sealed, record_repo=str(rec))["stage"] == "5-unsealed"
    with pytest.raises(ProtocolOrderError):
        protocol.evaluate(sealed, str(tmp_path / "o2"), record_repo=str(rec), unseal=True)


def test_unseal_marker_in_separate_clone_record_repo(sealed, tmp_path):
    rec = tmp_path / "clone"
    git(sealed, "clone", "-q", str(sealed), str(rec))
    git(rec, "checkout", "-q", "--detach", "HEAD")
    protocol.evaluate(sealed, str(tmp_path / "o1"), record_repo=str(rec), unseal=True)
    assert git(rec, "status", "--porcelain") == ""
    assert len(unseal_refs(rec)) == 1 and len(unseal_refs(sealed)) == 1
    # remove every trace from the run repo; the record repo still remembers
    (sealed / "seal" / "unsealed.json").unlink()
    git(sealed, "update-ref", "-d", unseal_refs(sealed)[0])
    with pytest.raises(ProtocolOrderError, match="ref refs/sealbench/unseal"):
        protocol.evaluate(sealed, str(tmp_path / "o2"), record_repo=str(rec), unseal=True)


def test_committed_unseal_marker_found_in_history(sealed, tmp_path):
    protocol.evaluate(sealed, str(tmp_path / "o1"), unseal=True)
    commit_all(sealed, "record unseal")
    git(sealed, "update-ref", "-d", unseal_refs(sealed)[0])
    git(sealed, "rm", "-q", "seal/unsealed.json")
    git(sealed, "commit", "-q", "-m", "try to forget the unseal")
    with pytest.raises(ProtocolOrderError, match="commit"):
        protocol.evaluate(sealed, str(tmp_path / "o2"), unseal=True)


def test_generator_args_recorded(repo):
    do_init(repo)
    make_data(repo)
    r = protocol.seal_labels(repo, str(repo / "data" / "tables"), str(labels_path(repo)),
                             commit=True, generator_args={"seed": 7})
    doc = json.loads((repo / "seal" / "sealed_labels.json").read_text())
    assert r["generator_args"] == doc["generator_args"] == {"seed": "7"}
