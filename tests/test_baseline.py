"""Test della baseline (gate "non peggiorare")."""

import json
import subprocess
import sys

from greenindex.baseline import apply_baseline, build_baseline, load_baseline, write_baseline
from greenindex.rules import Violation


def _v(rule_id="GC040", path="app.py", line=1, snippet="print('debug')"):
    return Violation(rule_id=rule_id, path=path, line=line, snippet=snippet)


def test_roundtrip(tmp_path):
    violations = [_v(), _v(rule_id="GC030", snippet="SELECT * FROM t", line=3)]
    path = tmp_path / "baseline.json"
    assert write_baseline(violations, str(path)) == 2
    counts = load_baseline(str(path))
    assert sum(counts.values()) == 2


def test_apply_baseline_filters_known_violations():
    old = [_v(line=1), _v(line=5, rule_id="GC030", snippet="SELECT * FROM t")]
    counts = build_baseline(old)
    # Stessa violazione spostata di riga: il fingerprint (regola+file+snippet)
    # resta stabile e viene assorbita; quella nuova no.
    now = [_v(line=10), _v(rule_id="GC020", snippet="requests.get(url)", line=2)]
    kept, suppressed = apply_baseline(now, counts)
    assert suppressed == 1
    assert [v.rule_id for v in kept] == ["GC020"]


def test_duplicate_lines_are_counted():
    # Due occorrenze identiche in baseline assorbono al massimo due occorrenze.
    old = [_v(line=1), _v(line=2)]
    counts = build_baseline(old)
    now = [_v(line=1), _v(line=2), _v(line=3)]
    kept, suppressed = apply_baseline(now, counts)
    assert suppressed == 2
    assert len(kept) == 1


def test_invalid_baseline_raises(tmp_path):
    path = tmp_path / "bad.json"
    path.write_text(json.dumps({"hello": "world"}), encoding="utf-8")
    try:
        load_baseline(str(path))
        raise AssertionError("doveva sollevare ValueError")
    except ValueError:
        pass


def test_cli_write_and_apply_baseline(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "app.py").write_text("print('debug')\n", encoding="utf-8")

    def run(*extra):
        return subprocess.run(
            [sys.executable, "-m", "greenindex", "analyze", str(repo),
             "--quiet", "--min-score", "100", *extra],
            capture_output=True, text=True,
        )

    # Senza baseline il gate a 100 fallisce (c'è un GC040).
    assert run("--no-baseline").returncode == 1
    # Fotografa la baseline: il gate viene saltato.
    assert run("--write-baseline").returncode == 0
    assert (repo / ".greenindex-baseline.json").exists()
    # Con la baseline auto-rilevata la violazione storica non conta più.
    assert run().returncode == 0
    # Una violazione NUOVA fa scattare di nuovo il gate.
    (repo / "app.py").write_text("print('debug')\nprint('nuovo debug')\n", encoding="utf-8")
    assert run().returncode == 1
