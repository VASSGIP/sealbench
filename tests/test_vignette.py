"""Smoke test: the worked vignette runs end to end and is reproducible."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "examples" / "trivial_baseline_gate" / "run_vignette.py"


def run(work: Path, n: int = 20) -> str:
    p = subprocess.run([sys.executable, str(SCRIPT), "--workdir", str(work), "--keep",
                        "--n-per-regime", str(n)], capture_output=True, text=True)
    assert p.returncode == 0, p.stdout + p.stderr
    return p.stdout


def test_vignette_runs_and_is_reproducible(tmp_path):
    out1 = run(tmp_path / "w1")
    out2 = run(tmp_path / "w2")
    for text in (out1, out2):
        assert "[5/5] evaluated 60 IDs" in text
        assert "TautologyWarning" in text
        assert text.count("already unsealed") == 2
        assert "found: ref refs/sealbench/unseal/" in text
        assert "vignette results" in text
    s1 = (tmp_path / "w1" / "out" / "summary.json").read_bytes()
    s2 = (tmp_path / "w2" / "out" / "summary.json").read_bytes()
    assert s1 == s2
    assert (tmp_path / "w1" / "out" / "gates.csv").read_bytes() == \
        (tmp_path / "w2" / "out" / "gates.csv").read_bytes()
    summary = json.loads(s1)
    names = [t["name"] for t in summary["report"]["tautology_checks"]]
    assert names == ["oracle_label_rule_accuracy", "always_signal_balanced_accuracy"]
    assert all(t["is_tautological"] for t in summary["report"]["tautology_checks"])
    assert [g["name"] for g in summary["gates"]][:2] == [
        "G1_beats_baselines_exchangeable", "G2_beats_baselines_confounded"]
