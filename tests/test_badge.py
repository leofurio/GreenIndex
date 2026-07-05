"""Test del badge SVG."""

import subprocess
import sys
import xml.etree.ElementTree as ET

from greenindex.analyzer import AnalysisResult, FileStat
from greenindex.badge import render_badge
from greenindex.scoring import compute_green_index


def _index(code_lines=1000, violations=()):
    res = AnalysisResult(root=".")
    res.files.append(FileStat(path="a.py", language="python",
                              code_lines=code_lines, bytes=0))
    res.violations.extend(violations)
    return compute_green_index(res)


def test_badge_is_valid_svg_with_score_and_grade():
    index = _index()
    svg = render_badge(index)
    root = ET.fromstring(svg)  # deve essere XML valido
    assert root.tag.endswith("svg")
    assert "100" in svg
    assert "· A" in svg
    assert index.grade_color in svg


def test_cli_writes_badge(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "app.py").write_text("x = 1\n", encoding="utf-8")
    badge = tmp_path / "badge.svg"
    proc = subprocess.run(
        [sys.executable, "-m", "greenindex", "analyze", str(repo),
         "--quiet", "--badge", str(badge)],
        capture_output=True, text=True,
    )
    assert proc.returncode == 0
    content = badge.read_text(encoding="utf-8")
    assert content.startswith("<svg")
    assert "GreenIndex" in content
