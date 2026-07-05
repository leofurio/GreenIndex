"""Test delle soppressioni inline `greenindex: ignore`."""

from greenindex.analyzer import Analyzer
from greenindex.suppress import parse_suppressions


def _rule_ids(result):
    return [v.rule_id for v in result.violations]


def test_parse_same_line_all_rules():
    supp = parse_suppressions("x = 1  # greenindex: ignore\n", language="python")
    assert supp.is_suppressed(1, "GC003")
    assert supp.is_suppressed(1, "GC040")
    assert not supp.is_suppressed(2, "GC003")


def test_parse_specific_rules():
    supp = parse_suppressions("x = 1  # greenindex: ignore GC003, GC040\n",
                              language="python")
    assert supp.is_suppressed(1, "GC003")
    assert supp.is_suppressed(1, "GC040")
    assert not supp.is_suppressed(1, "GC020")


def test_comment_only_line_applies_to_next_line():
    src = "# greenindex: ignore GC040\nprint('debug')\n"
    supp = parse_suppressions(src, language="python")
    assert supp.is_suppressed(2, "GC040")
    assert not supp.is_suppressed(1, "GC040")


def test_ignore_file():
    supp = parse_suppressions("# greenindex: ignore-file\nprint('x')\n",
                              language="python")
    assert supp.ignore_file
    assert supp.is_suppressed(99, "GC040")


def test_analyzer_respects_inline_suppression():
    src = "print('debug a')\nprint('debug b')  # greenindex: ignore GC040\n"
    analyzer = Analyzer(use_repo_config=False)
    result = analyzer.analyze_source("app.py", src, language="python")
    gc040 = [v for v in result.violations if v.rule_id == "GC040"]
    assert len(gc040) == 1
    assert gc040[0].line == 1


def test_analyzer_respects_ignore_file():
    src = "# greenindex: ignore-file\nprint('debug')\nquery = 'SELECT * FROM t'\n"
    analyzer = Analyzer(use_repo_config=False)
    result = analyzer.analyze_source("app.py", src, language="python")
    assert result.violations == []


def test_suppression_works_for_sql_comments():
    src = "SELECT * FROM utenti; -- greenindex: ignore GC030\n"
    analyzer = Analyzer(use_repo_config=False)
    result = analyzer.analyze_source("query.sql", src, language="sql")
    assert "GC030" not in _rule_ids(result)


def test_unrelated_rule_not_suppressed():
    # Il marcatore elenca una regola diversa: GC040 resta segnalato.
    src = "print('debug')  # greenindex: ignore GC003\n"
    analyzer = Analyzer(use_repo_config=False)
    result = analyzer.analyze_source("app.py", src, language="python")
    assert "GC040" in _rule_ids(result)
