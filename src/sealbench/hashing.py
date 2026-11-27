"""Deterministic hashing and JSON serialisation helpers."""

from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path
from typing import Any

CHUNK = 1 << 20


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: str | Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        while True:
            block = fh.read(CHUNK)
            if not block:
                break
            h.update(block)
    return h.hexdigest()


def _clean(obj: Any) -> Any:
    """Convert NaN/inf to None and numpy scalars to Python scalars."""
    if isinstance(obj, dict):
        return {str(k): _clean(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_clean(v) for v in obj]
    if hasattr(obj, "item") and callable(obj.item) and not isinstance(obj, (str, bytes)):
        try:
            obj = obj.item()
        except (TypeError, ValueError):
            pass
    if isinstance(obj, float) and not math.isfinite(obj):
        return None
    return obj


def canonical_json(obj: Any) -> str:
    """Compact, key-sorted JSON used for hashing and for ``.jsonl`` lines."""
    return json.dumps(_clean(obj), sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False, allow_nan=False)


def pretty_json(obj: Any) -> str:
    """Indented, key-sorted JSON with a trailing newline (deterministic)."""
    return json.dumps(_clean(obj), sort_keys=True, indent=2,
                      ensure_ascii=False, allow_nan=False) + "\n"


def write_json(path: str | Path, obj: Any) -> str:
    """Write ``obj`` as pretty JSON and return the SHA-256 of the bytes."""
    data = pretty_json(obj).encode("utf-8")
    Path(path).write_bytes(data)
    return sha256_bytes(data)


def read_json(path: str | Path) -> Any:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def ids_digest(ids: list[str]) -> str:
    """Hash of a sorted ID list, one ID per line."""
    return sha256_bytes(("\n".join(sorted(ids)) + "\n").encode("utf-8"))
