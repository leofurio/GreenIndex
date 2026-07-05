"""Test della configurazione per-repository (.greenindex.toml)."""

import os

from greenindex.analyzer import Analyzer
from greenindex.config import load_config


def _write(tmp_path, name, content):
    path = tmp_path / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return path


def test_load_config_missing(tmp_path):
    cfg = load_config(str(tmp_path))
    assert cfg.source is None
    assert cfg.disable == set()
    assert cfg.k is None


def test_load_config_toml(tmp_path):
    _write(tmp_path, ".greenindex.toml", """
[greenindex]
disable = ["gc041", "GC051"]
exclude = ["migrations/*", "vendor"]
k = 1.5
min_score = 70
baseline = "custom-baseline.json"
""")
    cfg = load_config(str(tmp_path))
    assert cfg.disable == {"GC041", "GC051"}
    assert cfg.exclude == ["migrations/*", "vendor"]
    assert cfg.k == 1.5
    assert cfg.min_score == 70.0
    assert cfg.baseline == "custom-baseline.json"


def test_load_config_from_pyproject(tmp_path):
    _write(tmp_path, "pyproject.toml", """
[project]
name = "demo"

[tool.greenindex]
disable = ["GC040"]
""")
    cfg = load_config(str(tmp_path))
    assert cfg.disable == {"GC040"}


def test_invalid_toml_reports_error(tmp_path):
    _write(tmp_path, ".greenindex.toml", "questo non è TOML [[[")
    cfg = load_config(str(tmp_path))
    assert cfg.errors


def test_analyzer_applies_disable_from_config(tmp_path):
    _write(tmp_path, ".greenindex.toml", "[greenindex]\ndisable = [\"GC040\"]\n")
    _write(tmp_path, "app.py", "print('debug')\n")
    result = Analyzer().analyze(str(tmp_path))
    assert "GC040" not in [v.rule_id for v in result.violations]
    # La disattivazione vale solo per quella run: l'istanza resta riutilizzabile.
    assert "GC040" in Analyzer().enabled_ids


def test_analyzer_applies_exclude_from_config(tmp_path):
    _write(tmp_path, ".greenindex.toml", "[greenindex]\nexclude = [\"legacy\"]\n")
    _write(tmp_path, "legacy/old.py", "print('debug')\n")
    _write(tmp_path, "app.py", "x = 1\n")
    result = Analyzer().analyze(str(tmp_path))
    assert [v.rule_id for v in result.violations] == []
    analyzed = {f.path.replace(os.sep, "/") for f in result.files}
    assert "app.py" in analyzed
    assert not any(p.startswith("legacy/") for p in analyzed)


def test_constructor_disabled_and_exclude():
    analyzer = Analyzer(disabled=["gc040"], use_repo_config=False)
    result = analyzer.analyze_source("app.py", "print('debug')\n", language="python")
    assert "GC040" not in [v.rule_id for v in result.violations]
