"""The five-step commitment protocol.

1. :func:`init`         - register generator / scorer / evaluator / gates and
                          freeze their SHA-256 hashes (``seal/protocol.json``).
2. :func:`seal_labels`  - hash the sorted dataset manifest and the labels,
                          write ``seal/sealed_labels.json``, ``chmod 000`` the
                          label file.
3. :func:`guard`        - pre-scoring check: sealed labels committed at HEAD,
                          clean tree, label file locked. Scoring refuses
                          otherwise.
4. :func:`seal_scores`  - aggregate blind scores into a sorted
                          ``seal/scores.jsonl``, enforce completeness, hash it
                          into ``seal/sealed_scores.json``.
5. :func:`evaluate`     - verify every hash, unlock labels, evaluate the frozen
                          gates, re-lock labels, write outputs + provenance.

Every step writes a file that must be **committed** before the next step will
run. The seal is a commitment, not secrecy: what matters is that the hashes
exist in git history before the result is known.
"""

from __future__ import annotations

import datetime as _dt
import importlib
import importlib.util
import json
import os
import platform
import stat
import subprocess
import sys
from pathlib import Path
from typing import Any

from . import __version__
from . import gitutil
from .errors import (CompletenessError, HashMismatchError, LabelsReadableError,
                     ProtocolOrderError, SealError)
from .gates import GATE_COLUMNS, apply_gates, load_gates, rows_to_csv
from .hashing import (canonical_json, ids_digest, pretty_json, read_json,
                      sha256_bytes, sha256_file, write_json)

SEAL_DIR = "seal"
PROTOCOL = f"{SEAL_DIR}/protocol.json"
MANIFEST = f"{SEAL_DIR}/manifest.json"
SEALED_LABELS = f"{SEAL_DIR}/sealed_labels.json"
SCORES = f"{SEAL_DIR}/scores.jsonl"
SEALED_SCORES = f"{SEAL_DIR}/sealed_scores.json"
DEVIATIONS = f"{SEAL_DIR}/deviations.jsonl"
DEVIATIONS_MD = f"{SEAL_DIR}/DEVIATIONS.md"
UNSEALED = f"{SEAL_DIR}/unsealed.json"
UNSEAL_REF_PREFIX = "refs/sealbench/unseal"
ROLES = ("generator", "scorer", "evaluator", "gates")


def _now() -> str:
    return _dt.datetime.now(_dt.timezone.utc).replace(microsecond=0).isoformat()


def _rel(root: Path, path: str | Path, what: str) -> str:
    p = Path(path)
    p = (p if p.is_absolute() else Path.cwd() / p).resolve()
    try:
        return p.relative_to(root).as_posix()
    except ValueError:
        raise SealError(f"{what} must live inside the repository: {path}") from None


def _require_committed(repo: Path, rel: str, what: str, disk_root: Path | None = None) -> bytes:
    """File must exist, be tracked, and match HEAD byte-for-byte."""
    disk = (disk_root or repo) / rel
    if not disk.is_file():
        raise ProtocolOrderError(f"{what} not found: {rel}")
    committed = gitutil.show_head(repo, rel)
    if committed is None:
        raise ProtocolOrderError(f"{what} ({rel}) is not committed at HEAD; commit it first")
    data = disk.read_bytes()
    if committed != data:
        raise HashMismatchError(f"{what} ({rel}) on disk differs from the committed version")
    return data


# --------------------------------------------------------------------------
# Label lock
# --------------------------------------------------------------------------
def label_lock_status(path: str | Path) -> dict:
    """Report whether a label file is locked.

    Locked means permission bits are exactly ``000`` (checked explicitly with
    ``stat.S_IMODE``, which also works for root, who bypasses permissions)
    and, for non-root users, ``os.access(path, R_OK)`` is false.
    """
    st = os.stat(path)
    mode = stat.S_IMODE(st.st_mode)
    is_root = hasattr(os, "geteuid") and os.geteuid() == 0
    access = None if is_root else os.access(path, os.R_OK)
    locked = mode == 0 and access is not True
    return {"mode": f"{mode:03o}", "os_access_readable": access, "locked": locked,
            "root": is_root}


def lock_labels(path: str | Path) -> None:
    os.chmod(path, 0)


def require_locked(path: Path, step: str) -> dict:
    if not path.exists():
        raise ProtocolOrderError(f"{step}: sealed label file is missing: {path.name}")
    status = label_lock_status(path)
    if not status["locked"]:
        raise LabelsReadableError(
            f"{step}: refusing to continue - label file '{path.name}' is readable "
            f"(mode {status['mode']}); labels must stay chmod 000 until unseal")
    return status


# --------------------------------------------------------------------------
# Manifest
# --------------------------------------------------------------------------
def build_manifest(datasets_dir: Path) -> list[dict]:
    """Sorted manifest of dataset files: ``id`` = file stem, plus SHA-256."""
    if not datasets_dir.is_dir():
        raise SealError(f"datasets directory not found: {datasets_dir}")
    entries: dict[str, dict] = {}
    for f in sorted(datasets_dir.iterdir()):
        if f.name.startswith(".") or not f.is_file():
            continue
        did = f.stem
        if did in entries:
            raise CompletenessError(f"duplicate dataset ID '{did}' "
                                    f"({entries[did]['file']} and {f.name})")
        entries[did] = {"id": did, "file": f.name, "sha256": sha256_file(f),
                        "bytes": f.stat().st_size}
    if not entries:
        raise CompletenessError(f"datasets directory is empty: {datasets_dir.name}")
    return [entries[k] for k in sorted(entries)]


def _compare_ids(a_name: str, a: list[str], b_name: str, b: list[str]) -> None:
    sa, sb = set(a), set(b)
    dup_a = sorted({x for x in a if a.count(x) > 1}) if len(sa) != len(a) else []
    dup_b = sorted({x for x in b if b.count(x) > 1}) if len(sb) != len(b) else []
    problems = []
    if dup_a:
        problems.append(f"duplicate IDs in {a_name}: {dup_a[:10]}")
    if dup_b:
        problems.append(f"duplicate IDs in {b_name}: {dup_b[:10]}")
    missing, extra = sorted(sb - sa), sorted(sa - sb)
    if missing:
        problems.append(f"{len(missing)} ID(s) in {b_name} missing from {a_name}: {missing[:10]}")
    if extra:
        problems.append(f"{len(extra)} ID(s) in {a_name} not in {b_name}: {extra[:10]}")
    if problems:
        raise CompletenessError("completeness check failed: " + "; ".join(problems))


def _parse_jsonl(data: bytes, what: str) -> list[dict]:
    rows = []
    for i, line in enumerate(data.decode("utf-8").splitlines(), 1):
        if not line.strip():
            continue
        try:
            obj = json.loads(line)
        except ValueError as exc:
            raise SealError(f"{what}: line {i} is not valid JSON: {exc}") from exc
        if not isinstance(obj, dict) or not isinstance(obj.get("id"), str):
            raise SealError(f"{what}: line {i} must be an object with a string 'id'")
        rows.append(obj)
    return rows


# --------------------------------------------------------------------------
# Step 1: init
# --------------------------------------------------------------------------
def _protocol_files(root: Path, proto: dict, check_root: Path | None = None) -> None:
    """Re-hash every registered file (in ``check_root``) against the lock."""
    base = check_root or root
    for role in ROLES:
        entry = proto["files"][role]
        path = base / entry["path"]
        if not path.is_file():
            raise HashMismatchError(f"registered {role} file is missing: {entry['path']}")
        actual = sha256_file(path)
        if actual != entry["sha256"]:
            raise HashMismatchError(
                f"frozen {role} has drifted: {entry['path']} sha256 {actual[:12]} "
                f"!= registered {entry['sha256'][:12]}")
    if sha256_bytes(canonical_json(proto["files"]).encode()) != proto["protocol_hash"]:
        raise HashMismatchError("protocol_hash does not match the registered file list")
    gates = load_gates(base / proto["files"]["gates"]["path"])
    if sha256_bytes(canonical_json(gates).encode()) != proto["thresholds_sha256"]:
        raise HashMismatchError("frozen thresholds (gates.json) have drifted")


def init(repo: str | Path, generator: str, scorer: str, evaluator: str, gates: str,
         commit: bool = False) -> dict:
    root = gitutil.repo_root(repo)
    gitutil.require_clean(root, "init")
    if (root / PROTOCOL).exists():
        raise ProtocolOrderError(f"{PROTOCOL} already exists; the protocol is already registered")
    files = {}
    for role, path in zip(ROLES, (generator, scorer, evaluator, gates)):
        rel = _rel(root, path, f"{role} file")
        _require_committed(root, rel, f"{role} file")
        files[role] = {"path": rel, "sha256": sha256_file(root / rel)}
    spec = load_gates(root / files["gates"]["path"])
    proto = {
        "schema": "sealbench.protocol/v1",
        "sealbench_version": __version__,
        "files": files,
        "protocol_hash": sha256_bytes(canonical_json(files).encode()),
        "thresholds_sha256": sha256_bytes(canonical_json(spec).encode()),
        "registered_at_commit": gitutil.head_commit(root),
        "created_utc": _now(),
    }
    (root / SEAL_DIR).mkdir(exist_ok=True)
    write_json(root / PROTOCOL, proto)
    if commit:
        proto["commit"] = gitutil.commit_paths(
            root, [PROTOCOL], f"sealbench step 1: register protocol {proto['protocol_hash'][:12]}")
    return proto


def _load_protocol(root: Path, step: str, check_root: Path | None = None) -> dict:
    src = check_root or root
    if not (src / PROTOCOL).exists():
        raise ProtocolOrderError(f"{step}: run 'sealbench init' first ({PROTOCOL} missing)")
    _require_committed(src, PROTOCOL, "protocol lock")
    proto = read_json(src / PROTOCOL)
    _protocol_files(root, proto, check_root=src)
    return proto


# --------------------------------------------------------------------------
# Step 2: seal labels
# --------------------------------------------------------------------------
def seal_labels(repo: str | Path, datasets: str, labels: str, commit: bool = False,
                generator_args: dict | None = None) -> dict:
    root = gitutil.repo_root(repo)
    gitutil.require_clean(root, "seal-labels")
    proto = _load_protocol(root, "seal-labels")
    if (root / SEALED_LABELS).exists():
        raise ProtocolOrderError(f"{SEALED_LABELS} already exists; labels are already sealed")
    ds_rel = _rel(root, datasets, "datasets directory")
    lab_rel = _rel(root, labels, "labels file")
    lab_path = root / lab_rel
    if not lab_path.is_file():
        raise SealError(f"labels file not found: {lab_rel}")
    if gitutil.is_tracked(root, lab_rel):
        raise SealError(f"labels file {lab_rel} is tracked by git; keep labels out of git "
                        "(gitignore them) - only their hash is committed")
    if label_lock_status(lab_path)["locked"]:
        raise SealError(f"labels file {lab_rel} is already locked")

    manifest = build_manifest(root / ds_rel)
    manifest_ids = [e["id"] for e in manifest]
    raw = lab_path.read_bytes()
    rows = _parse_jsonl(raw, "labels")
    _compare_ids("labels", [r["id"] for r in rows], "manifest", manifest_ids)

    manifest_doc = {"schema": "sealbench.manifest/v1", "datasets_dir": ds_rel,
                    "n_ids": len(manifest), "entries": manifest}
    manifest_sha = write_json(root / MANIFEST, manifest_doc)
    sealed = {
        "schema": "sealbench.sealed_labels/v1",
        "protocol_hash": proto["protocol_hash"],
        "datasets_dir": ds_rel,
        "manifest_file": MANIFEST,
        "manifest_sha256": manifest_sha,
        "labels_file": lab_rel,
        "labels_sha256": sha256_bytes(raw),
        "n_ids": len(manifest_ids),
        "ids_sha256": ids_digest(manifest_ids),
        "generator_args": {str(k): str(v) for k, v in sorted((generator_args or {}).items())},
        "sealed_at_commit": gitutil.head_commit(root),
        "created_utc": _now(),
    }
    write_json(root / SEALED_LABELS, sealed)
    lock_labels(lab_path)
    sealed["lock"] = require_locked(lab_path, "seal-labels")
    if commit:
        sealed["commit"] = gitutil.commit_paths(
            root, [MANIFEST, SEALED_LABELS],
            f"sealbench step 2: seal labels {sealed['labels_sha256'][:12]} "
            f"+ manifest {manifest_sha[:12]}")
    return sealed


# --------------------------------------------------------------------------
# Step 3: guard (pre-scoring)
# --------------------------------------------------------------------------
def _load_sealed_labels(root: Path, proto: dict, step: str,
                        check_root: Path | None = None) -> tuple[dict, list[dict]]:
    src = check_root or root
    if not (root / SEALED_LABELS).exists():
        raise ProtocolOrderError(f"{step}: run 'sealbench seal-labels' first")
    _require_committed(src, SEALED_LABELS, "sealed labels record", disk_root=root)
    sealed_bytes = (root / SEALED_LABELS).read_bytes()
    sealed = json.loads(sealed_bytes)
    if sealed["protocol_hash"] != proto["protocol_hash"]:
        raise HashMismatchError("sealed labels were made under a different protocol hash")
    mbytes = _require_committed(src, MANIFEST, "manifest", disk_root=root)
    if sha256_bytes(mbytes) != sealed["manifest_sha256"]:
        raise HashMismatchError("manifest.json does not match manifest_sha256 in sealed labels")
    manifest = json.loads(mbytes)["entries"]
    current = build_manifest(root / sealed["datasets_dir"])
    if current != manifest:
        changed = sorted({e["id"] for e in current} ^ {e["id"] for e in manifest}) or \
            [a["id"] for a, b in zip(current, manifest) if a != b]
        raise HashMismatchError(f"datasets on disk no longer match the sealed manifest "
                                f"(e.g. {changed[:5]})")
    if ids_digest([e["id"] for e in manifest]) != sealed["ids_sha256"]:
        raise HashMismatchError("manifest IDs do not match ids_sha256 in sealed labels")
    return sealed, manifest


def guard(repo: str | Path) -> dict:
    """Pre-scoring guard. Raises unless blind scoring is allowed."""
    root = gitutil.repo_root(repo)
    gitutil.require_clean(root, "guard")
    proto = _load_protocol(root, "guard")
    sealed, manifest = _load_sealed_labels(root, proto, "guard")
    lock = require_locked(root / sealed["labels_file"], "guard")
    return {"ok": True, "head": gitutil.head_commit(root), "n_ids": len(manifest),
            "labels_lock": lock, "protocol_hash": proto["protocol_hash"],
            "datasets_dir": sealed["datasets_dir"]}


def score(repo: str | Path, out: str, extra_args: list[str] | None = None) -> dict:
    """Run the registered scorer after the guard passes."""
    g = guard(repo)
    root = gitutil.repo_root(repo)
    proto = read_json(root / PROTOCOL)
    out_path = Path(out).resolve()
    if out_path.exists() and any(out_path.iterdir()):
        raise SealError(f"score output directory is not empty: {out}")
    out_path.mkdir(parents=True, exist_ok=True)
    argv = [sys.executable, str(root / proto["files"]["scorer"]["path"]),
            "--datasets", str(root / g["datasets_dir"]), "--out", str(out_path),
            *(extra_args or [])]
    proc = subprocess.run(argv, cwd=root)
    if proc.returncode != 0:
        raise SealError(f"scorer exited with status {proc.returncode}")
    return {**g, "out": str(out_path)}


# --------------------------------------------------------------------------
# Step 4: seal scores
# --------------------------------------------------------------------------
def aggregate_scores(scores_dir: Path) -> list[dict]:
    if not scores_dir.is_dir():
        raise SealError(f"scores directory not found: {scores_dir}")
    rows, origin = [], {}
    dups = []
    for f in sorted(scores_dir.glob("*.json")):
        obj = read_json(f)
        if not isinstance(obj, dict) or not isinstance(obj.get("id"), str):
            raise SealError(f"score file {f.name} must be an object with a string 'id'")
        if obj["id"] in origin:
            dups.append(f"{obj['id']} ({origin[obj['id']]}, {f.name})")
        origin[obj["id"]] = f.name
        rows.append(obj)
    if dups:
        raise CompletenessError(f"duplicate scored IDs: {dups[:10]}")
    return sorted(rows, key=lambda r: r["id"])


def seal_scores(repo: str | Path, scores_dir: str, commit: bool = False) -> dict:
    root = gitutil.repo_root(repo)
    g = guard(root)
    proto = read_json(root / PROTOCOL)
    if (root / SEALED_SCORES).exists():
        raise ProtocolOrderError(f"{SEALED_SCORES} already exists; scores are already sealed")
    sealed_labels_bytes = (root / SEALED_LABELS).read_bytes()
    sealed_labels = json.loads(sealed_labels_bytes)
    manifest = read_json(root / MANIFEST)["entries"]
    rows = aggregate_scores(Path(scores_dir).resolve())
    _compare_ids("scores", [r["id"] for r in rows], "manifest", [e["id"] for e in manifest])
    data = "".join(canonical_json(r) + "\n" for r in rows).encode("utf-8")
    (root / SCORES).write_bytes(data)
    # labels must still be locked at the moment scores are sealed
    lock = require_locked(root / sealed_labels["labels_file"], "seal-scores")
    sealed = {
        "schema": "sealbench.sealed_scores/v1",
        "protocol_hash": proto["protocol_hash"],
        "scorer_sha256": proto["files"]["scorer"]["sha256"],
        "sealed_labels_sha256": sha256_bytes(sealed_labels_bytes),
        "scores_file": SCORES,
        "scores_sha256": sha256_bytes(data),
        "n_ids": len(rows),
        "ids_sha256": ids_digest([r["id"] for r in rows]),
        "sealed_at_commit": g["head"],
        "created_utc": _now(),
    }
    write_json(root / SEALED_SCORES, sealed)
    sealed["labels_lock"] = lock
    if commit:
        sealed["commit"] = gitutil.commit_paths(
            root, [SCORES, SEALED_SCORES],
            f"sealbench step 4: seal scores {sealed['scores_sha256'][:12]}")
    return sealed


# --------------------------------------------------------------------------
# Deviations
# --------------------------------------------------------------------------
def _render_deviations_md(entries: list[dict]) -> str:
    lines = ["# Deviations log", "",
             "Generated by `sealbench log-deviation`. Each entry is also a line in",
             "`deviations.jsonl`, whose SHA-256 is recorded in `provenance.json`.", ""]
    for i, e in enumerate(entries, 1):
        lines += [f"## D{i} ({e['phase']}) - {e['timestamp_utc']}", "",
                  f"- category: {e['category']}",
                  f"- logged at commit: `{e['head_commit']}`",
                  f"- protocol stage: {e['stage']}", "", e["message"], ""]
    return "\n".join(lines)


def find_unseal_records(*repos: Path | None) -> list[dict]:
    """Every record of an earlier unseal, from all persistent sources.

    Sources, per repository (run repo and, if given, the record repo):

    * git refs under ``refs/sealbench/unseal/`` - written by ``evaluate``
      *before* labels are read; they live in the shared git directory, so
      they are not part of any working tree and are not removed by deleting
      or cleaning files (all worktrees of one repository share them);
    * any commit, on any branch, that contains ``seal/unsealed.json``;
    * the local ``seal/unsealed.json`` file.
    """
    found: dict[tuple, dict] = {}
    seen_dirs: set[Path] = set()
    for repo in repos:
        if repo is None:
            continue
        candidates: list[tuple[str, bytes | None]] = []
        cdir = gitutil.common_dir(repo)
        if cdir not in seen_dirs:
            seen_dirs.add(cdir)
            for ref, obj in gitutil.list_refs(repo, UNSEAL_REF_PREFIX):
                candidates.append((f"ref {ref}", gitutil.read_object(repo, obj)))
            for c in gitutil.commits_touching(repo, UNSEALED):
                candidates.append((f"commit {c[:12]}:{UNSEALED}", gitutil.show_at(repo, c, UNSEALED)))
        if (repo / UNSEALED).is_file():
            candidates.append((f"file {UNSEALED}", (repo / UNSEALED).read_bytes()))
        for source, data in candidates:
            if not data:
                continue
            try:
                rec = json.loads(data)
            except ValueError:
                rec = {"unparseable": True}
            key = (rec.get("unseal_id"), rec.get("evaluation_count"), rec.get("unsealed_utc"))
            entry = found.setdefault(key, {**rec, "sources": []})
            entry["sources"].append(source)
    return sorted(found.values(), key=lambda r: (r.get("evaluation_count") or 0,
                                                 str(r.get("unsealed_utc"))))


def protocol_stage(root: Path, record: Path | None = None) -> str:
    if find_unseal_records(root, record):
        return "5-unsealed"
    if (root / SEALED_SCORES).exists():
        return "4-scores-sealed"
    if (root / SEALED_LABELS).exists():
        return "2-labels-sealed"
    if (root / PROTOCOL).exists():
        return "1-registered"
    return "0-uninitialised"


def log_deviation(repo: str | Path, message: str, category: str = "other",
                  commit: bool = False) -> dict:
    root = gitutil.repo_root(repo)
    if not message.strip():
        raise SealError("deviation message must not be empty")
    (root / SEAL_DIR).mkdir(exist_ok=True)
    stage = protocol_stage(root)
    entry = {"timestamp_utc": _now(),
             "phase": "post-unseal" if stage == "5-unsealed" else "pre-unseal",
             "category": category, "message": message.strip(), "stage": stage,
             "head_commit": gitutil.head_commit(root)}
    path = root / DEVIATIONS
    existing = path.read_bytes() if path.exists() else b""
    path.write_bytes(existing + (canonical_json(entry) + "\n").encode("utf-8"))
    entries = _parse_deviations(path.read_bytes())
    (root / DEVIATIONS_MD).write_text(_render_deviations_md(entries), encoding="utf-8")
    if commit:
        entry["commit"] = gitutil.commit_paths(
            root, [DEVIATIONS, DEVIATIONS_MD],
            f"sealbench: log {entry['phase']} deviation D{len(entries)}")
    return entry


def _parse_deviations(data: bytes) -> list[dict]:
    return [json.loads(ln) for ln in data.decode("utf-8").splitlines() if ln.strip()]


# --------------------------------------------------------------------------
# Step 5: audit / verify / evaluate
# --------------------------------------------------------------------------
def _audit(root: Path, record: Path | None, step: str, require_scores: bool) -> dict:
    checks: list[str] = []
    src = record or root
    if record is not None:
        gitutil.require_clean(record, f"{step} (record repo)")
        if not gitutil.is_detached(record):
            raise SealError(f"{step}: --record-repo must be a detached checkout "
                            "(e.g. 'git worktree add --detach <dir> <commit>')")
        checks.append("record repo is a clean detached checkout")
        for rel in (PROTOCOL, MANIFEST, SEALED_LABELS, SCORES, SEALED_SCORES, DEVIATIONS):
            if (root / rel).exists():
                committed = gitutil.show_head(record, rel)
                if committed is None:
                    raise ProtocolOrderError(f"{step}: {rel} is not committed in the record repo")
                if committed != (root / rel).read_bytes():
                    raise HashMismatchError(f"{step}: {rel} in the run tree differs from "
                                            "the record repo's committed version")
        checks.append("run-tree seal files match the record repo byte-for-byte")
    else:
        gitutil.require_clean(root, step)
        checks.append("git tree is clean")

    proto = _load_protocol(root, step, check_root=src)
    checks.append("protocol lock committed; generator/scorer/evaluator/gates hashes unchanged")
    stage = protocol_stage(root, record)
    report: dict[str, Any] = {"stage": stage, "protocol": proto,
                              "head": gitutil.head_commit(src), "checks": checks}
    if stage in ("0-uninitialised", "1-registered"):
        if require_scores:
            raise ProtocolOrderError(f"{step}: labels and scores must be sealed first")
        return report

    sealed_labels, manifest = _load_sealed_labels(root, proto, step, check_root=src)
    checks.append("sealed labels + manifest committed; datasets match manifest")
    report["labels_lock"] = require_locked(root / sealed_labels["labels_file"], step)
    checks.append("label file is locked (chmod 000)")
    report["sealed_labels"] = sealed_labels
    report["manifest_ids"] = [e["id"] for e in manifest]

    if (root / SEALED_SCORES).exists():
        _require_committed(src, SEALED_SCORES, "sealed scores record", disk_root=root)
        sbytes = _require_committed(src, SCORES, "scores.jsonl", disk_root=root)
        sealed_scores = read_json(root / SEALED_SCORES)
        if sealed_scores["sealed_labels_sha256"] != sha256_bytes((root / SEALED_LABELS).read_bytes()):
            raise HashMismatchError("sealed scores reference a different sealed-labels record")
        if sealed_scores["scorer_sha256"] != proto["files"]["scorer"]["sha256"]:
            raise HashMismatchError("scores were sealed under a different scorer hash")
        if sha256_bytes(sbytes) != sealed_scores["scores_sha256"]:
            raise HashMismatchError("scores.jsonl does not match scores_sha256")
        score_rows = _parse_jsonl(sbytes, "scores.jsonl")
        score_ids = [r["id"] for r in score_rows]
        _compare_ids("scores", score_ids, "manifest", report["manifest_ids"])
        if ids_digest(score_ids) != sealed_scores["ids_sha256"] or \
                not (len(score_ids) == sealed_scores["n_ids"] == sealed_labels["n_ids"]):
            raise CompletenessError("scored ID count/digest does not match the sealed records")
        checks.append("scores.jsonl hash matches; scored IDs == manifest IDs")
        report["sealed_scores"] = sealed_scores
        report["score_rows"] = score_rows
    elif require_scores:
        raise ProtocolOrderError(f"{step}: run 'sealbench seal-scores' first")

    dev_path = root / DEVIATIONS
    if dev_path.exists():
        dbytes = _require_committed(src, DEVIATIONS, "deviations log", disk_root=root)
        entries = _parse_deviations(dbytes)
        report["deviations"] = {"file": DEVIATIONS, "sha256": sha256_bytes(dbytes),
                                "n_pre_unseal": sum(e["phase"] == "pre-unseal" for e in entries),
                                "n_post_unseal": sum(e["phase"] == "post-unseal" for e in entries),
                                "entries": entries}
        checks.append(f"deviations log committed ({len(entries)} entries)")
    else:
        report["deviations"] = {"file": None, "sha256": None, "n_pre_unseal": 0,
                                "n_post_unseal": 0, "entries": []}
    return report


def verify(repo: str | Path, record_repo: str | None = None,
           outputs: str | None = None) -> dict:
    """Read-only audit of an in-progress or completed run. Never mutates state."""
    root = gitutil.repo_root(repo)
    record = gitutil.repo_root(record_repo) if record_repo else None
    report = _audit(root, record, "verify", require_scores=False)
    if outputs:
        out = Path(outputs)
        prov = read_json(out / "provenance.json")
        for name, digest in prov["outputs"].items():
            if sha256_file(out / name) != digest:
                raise HashMismatchError(f"output {name} does not match provenance.json")
        for key in ("protocol_hash", "labels_sha256", "scores_sha256", "manifest_sha256"):
            expected = {"protocol_hash": report["protocol"]["protocol_hash"],
                        "labels_sha256": report.get("sealed_labels", {}).get("labels_sha256"),
                        "scores_sha256": report.get("sealed_scores", {}).get("scores_sha256"),
                        "manifest_sha256": report.get("sealed_labels", {}).get("manifest_sha256")}[key]
            if prov["hashes"][key] != expected:
                raise HashMismatchError(f"provenance {key} does not match the sealed records")
        report["checks"].append("outputs match provenance.json; provenance matches seals")
    report.pop("score_rows", None)
    report.pop("manifest_ids", None)
    return report


def _load_evaluator(path: Path):
    spec = importlib.util.spec_from_file_location(f"sealbench_evaluator_{sha256_file(path)[:12]}", path)
    if spec is None or spec.loader is None:
        raise SealError(f"cannot import evaluator {path}")
    module = importlib.util.module_from_spec(spec)
    old = sys.dont_write_bytecode
    sys.dont_write_bytecode = True  # never write __pycache__ into the record repo
    try:
        spec.loader.exec_module(module)
    finally:
        sys.dont_write_bytecode = old
    if not callable(getattr(module, "evaluate", None)):
        raise SealError("evaluator must define evaluate(labels, scores, params)")
    return module


def evaluate(repo: str | Path, out: str, record_repo: str | None = None,
             unseal: bool = False, allow_reevaluate: bool = False) -> dict:
    root = gitutil.repo_root(repo)
    record = gitutil.repo_root(record_repo) if record_repo else None
    src = record or root
    out_path = Path(out).resolve()
    if out_path.exists() and (not out_path.is_dir() or any(out_path.iterdir())):
        raise SealError(f"--out must be a new or empty directory: {out}")
    prior = find_unseal_records(root, record)
    if prior and not allow_reevaluate:
        where = "; ".join(s for r in prior for s in r["sources"])
        raise ProtocolOrderError("labels were already unsealed once; a second evaluation "
                                 "needs --allow-reevaluate and is recorded in provenance "
                                 f"(found: {where})")

    report = _audit(root, record, "evaluate", require_scores=True)
    if not unseal:
        report["unsealed"] = False
        report.pop("score_rows", None)
        report.pop("manifest_ids", None)
        return report

    sealed_labels = report["sealed_labels"]
    lab_path = root / sealed_labels["labels_file"]
    # Record the unseal in git *before* the labels are read, so an evaluation
    # that crashes half-way still counts as having seen the labels.
    count = max([r.get("evaluation_count") or 0 for r in prior], default=0) + 1
    scores_sha = report["sealed_scores"]["scores_sha256"]
    unseal_id = f"{scores_sha[:16]}-{count:04d}"
    unseal_ref = f"{UNSEAL_REF_PREFIX}/{scores_sha}/{count:04d}"
    started = {"schema": "sealbench.unsealed/v1", "status": "started",
               "unseal_id": unseal_id, "evaluation_count": count,
               "unsealed_utc": _now(), "evaluated_at_head": report["head"],
               "scores_sha256": scores_sha,
               "labels_sha256": sealed_labels["labels_sha256"],
               "protocol_hash": report["protocol"]["protocol_hash"],
               "out_dir_name": out_path.name}
    ref_repos = [root]
    if record is not None and gitutil.common_dir(record) != gitutil.common_dir(root):
        ref_repos.append(record)
    started_blob = {}
    for r in ref_repos:
        started_blob[r] = gitutil.write_blob(r, pretty_json(started).encode("utf-8"))
        gitutil.create_ref(r, unseal_ref, started_blob[r])
    os.chmod(lab_path, 0o400)
    try:
        raw = lab_path.read_bytes()
    finally:
        lock_labels(lab_path)
    relock = label_lock_status(lab_path)
    if sha256_bytes(raw) != sealed_labels["labels_sha256"]:
        raise HashMismatchError("label file content does not match labels_sha256")
    label_rows = _parse_jsonl(raw, "labels")
    label_ids = [r["id"] for r in label_rows]
    score_ids = [r["id"] for r in report["score_rows"]]
    _compare_ids("labels", label_ids, "manifest", report["manifest_ids"])
    _compare_ids("scores", score_ids, "labels", label_ids)

    proto = report["protocol"]
    spec = load_gates(src / proto["files"]["gates"]["path"])
    evaluator = _load_evaluator(src / proto["files"]["evaluator"]["path"])
    labels = {r["id"]: r for r in label_rows}
    scores = {r["id"]: r for r in report["score_rows"]}
    result = evaluator.evaluate(labels, scores, dict(spec.get("params", {})))
    if not isinstance(result, dict) or not isinstance(result.get("metrics"), dict):
        raise SealError("evaluator.evaluate must return a dict with a 'metrics' dict")

    gate_rows = apply_gates(spec, result["metrics"])
    overall = all(r["passed"] for r in gate_rows)
    out_path.mkdir(parents=True, exist_ok=True)
    hashes = {"protocol_hash": proto["protocol_hash"],
              "thresholds_sha256": proto["thresholds_sha256"],
              "manifest_sha256": sealed_labels["manifest_sha256"],
              "labels_sha256": sealed_labels["labels_sha256"],
              "scores_sha256": report["sealed_scores"]["scores_sha256"]}
    summary = {"schema": "sealbench.summary/v1", "overall_pass": overall,
               "n_ids": len(label_ids), "gates": gate_rows,
               "metrics": result["metrics"], "report": result.get("report", {}),
               "hashes": hashes,
               "deviations_pre_unseal": report["deviations"]["n_pre_unseal"]}
    outputs = {"summary.json": write_json(out_path / "summary.json", summary)}
    gates_csv = rows_to_csv(gate_rows, GATE_COLUMNS).encode("utf-8")
    (out_path / "gates.csv").write_bytes(gates_csv)
    outputs["gates.csv"] = sha256_bytes(gates_csv)
    for name, rows in sorted((result.get("tables") or {}).items()):
        if "/" in name or name in ("summary.json", "gates.csv", "provenance.json"):
            raise SealError(f"invalid evaluator table name: {name}")
        data = rows_to_csv(rows).encode("utf-8")
        (out_path / name).write_bytes(data)
        outputs[name] = sha256_bytes(data)

    provenance = {
        "schema": "sealbench.provenance/v1",
        "sealbench_version": __version__,
        "python": platform.python_version(),
        "platform": platform.platform(terse=True),
        "packages": _package_versions(),
        "hashes": hashes,
        "sealed_records": {
            "protocol.json": sha256_file(root / PROTOCOL),
            "manifest.json": sealed_labels["manifest_sha256"],
            "sealed_labels.json": sha256_file(root / SEALED_LABELS),
            "sealed_scores.json": sha256_file(root / SEALED_SCORES)},
        "registered_files": proto["files"],
        "commits": {"protocol_registered_at": proto["registered_at_commit"],
                    "labels_sealed_at": sealed_labels["sealed_at_commit"],
                    "scores_sealed_at": report["sealed_scores"]["sealed_at_commit"],
                    "evaluated_at_head": report["head"]},
        "record_repo": {"used": record is not None,
                        "detached": gitutil.is_detached(src)},
        "deviations": report["deviations"],
        "labels_lock_before_unseal": report["labels_lock"],
        "labels_lock_after_unseal": relock,
        "reevaluation": bool(prior),
        "previous_unseals": prior,
        "unseal_ref": unseal_ref,
        "checks": report["checks"],
        "overall_pass": overall,
        "outputs": outputs,
        "unsealed_utc": started["unsealed_utc"],
    }
    prov_sha = write_json(out_path / "provenance.json", provenance)
    final = {**started, "status": "completed", "summary_sha256": outputs["summary.json"],
             "provenance_sha256": prov_sha}
    final_bytes = pretty_json(final).encode("utf-8")
    for r in ref_repos:
        gitutil.move_ref(r, unseal_ref, gitutil.write_blob(r, final_bytes), started_blob[r])
    (root / UNSEALED).write_bytes(final_bytes)
    return {"summary": summary, "provenance": provenance, "out": str(out_path),
            "provenance_sha256": prov_sha}


def _package_versions() -> dict:
    out = {}
    for name in ("numpy", "scipy"):
        try:
            out[name] = importlib.import_module(name).__version__
        except ImportError:  # pragma: no cover
            out[name] = None
    return out
