"""Regressioni sulla precisione dei rilevatori: casi che NON vanno segnalati
(falsi positivi trovati su progetti reali) e i corrispondenti veri positivi."""

import pytest

from greenindex.analyzer import Analyzer, is_test_path
from greenindex.cli import main
from greenindex.textutils import mask_code, strip_comments


def _ids(name, src):
    result = Analyzer(use_repo_config=False).analyze_source(name, src)
    return [v.rule_id for v in result.violations]


@pytest.mark.parametrize("rule_id, name, src", [
    # Commenti e docstring non sono codice.
    ("GC061", "a.css", "/* animation: spin 1s infinite; */\n"),
    ("GC071", "a.html", "<!-- <img src='a.png'> -->\n"),
    ("GC030", "a.sql", "/* SELECT * FROM t */\n"),
    ("GC030", "a.py", 'def f():\n    """Evita\n    SELECT * FROM t\n    """\n'),
    ("GC022", "a.py", 'x = "requests.get(url)"\n'),
    ("GC001", "a.js", "const q = `\nfor(;;){ for(;;){} }\n`;\n"),
    # Chiamate e query su più righe.
    ("GC022", "a.py", "requests.get(\n    url,\n    timeout=5,\n)\n"),
    ("GC022", "a.py", "requests.get(url, **opzioni)\n"),
    ("GC023", "a.js", "fetch(url, {\n  signal: s\n});\n"),
    ("GC032", "a.sql", "UPDATE t SET a = 1\nWHERE id = 2;\n"),
    ("GC032", "a.py", 'db.execute("UPDATE t SET a = 1 "\n           "WHERE id = 2")\n'),
    ("GC032", "a.py", 'q = """\nDELETE FROM t\nWHERE id = 2\n"""\n'),
    # L'iterabile di un ciclo è valutato una volta sola.
    ("GC007", "a.py", "for x in sorted(y):\n    pass\n"),
    ("GC020", "a.py", "for x in requests.get(u, timeout=1).json():\n    pass\n"),
    ("GC020", "a.py", "r = [x for x in requests.get(u, timeout=1).json()]\n"),
    # Il corpo di una funzione definita in un ciclo non viene eseguito lì.
    ("GC001", "a.py", "for a in b:\n    def f():\n        for c in d:\n            pass\n"),
    # Visita lineare di dati annidati e sequenze letterali.
    ("GC001", "a.py", "for riga in tabella:\n    for cella in riga:\n        pass\n"),
    ("GC001", "a.py", "for x in dati:\n    for y in (1, 2):\n        pass\n"),
    ("GC001", "a.rs", "impl A for B {\n  fn f() { for a in b { } }\n}\n"),
    # Retry con backoff, ownership del file, join, pattern dinamico.
    ("GC003", "a.py", "while True:\n    try:\n        f()\n        break\n"
                      "    except E:\n        time.sleep(1)\n"),
    ("GC011", "a.py", "def f():\n    return open('x')\n"),
    ("GC011", "a.py", "with contextlib.closing(open('x')) as f:\n    pass\n"),
    ("GC012", "a.py", "s = ','.join([str(x) for x in y])\n"),
    ("GC004", "a.py", "for p in patterns:\n    re.search(p, testo)\n"),
])
def test_not_flagged(rule_id, name, src):
    assert rule_id not in _ids(name, src)


@pytest.mark.parametrize("rule_id, name, src", [
    ("GC022", "a.py", "requests.get(\n    url,\n    headers=h,\n)\ntimeout = 3\n"),
    ("GC023", "a.js", "fetch('/x?timeout=1');\n"),
    ("GC032", "a.sql", "DELETE FROM a;\nDELETE FROM b WHERE id = 1;\n"),
    ("GC032", "a.py", 'db.execute("DELETE FROM a")\nq = "SELECT a FROM b WHERE c"\n'),
    ("GC031", "a.py", 'q = "SELECT id FROM t"\n'),
    ("GC020", "a.py", "r = [requests.get(u, timeout=1) for u in urls]\n"),
    ("GC001", "a.py", "for i in range(n):\n    for j in range(i):\n        pass\n"),
    ("GC001", "a.rs", "impl A for B {\n  fn f() { for a in b { for c in d { } } }\n}\n"),
    ("GC003", "a.py", "while True:\n    f()\n    time.sleep(1)\n"),
    ("GC011", "a.py", "f = open('x')\n"),
])
def test_still_flagged(rule_id, name, src):
    assert rule_id in _ids(name, src)


def test_escaped_triple_quote_does_not_hide_code():
    masked = mask_code('x = """a \\""" b"""\nfor\n', "python")
    assert masked.splitlines()[1] == "for"


def test_js_regex_literal_is_not_a_string_start():
    assert "for" in mask_code("var r = /'/; for\n", "javascript")
    assert "b / c" in mask_code("a = b / c / d", "javascript")


def test_lexer_preserves_length_and_lines():
    src = "a = 1 # x\r\n'''\nq\n'''\n"
    for fn in (strip_comments, mask_code):
        out = fn(src, "python")
        assert len(out) == len(src)
        assert len(out.splitlines()) == len(src.splitlines())


def test_comments_do_not_inflate_code_lines():
    result = Analyzer().analyze_source("a.py", '"""Doc\nstring."""\n# commento\n\nx = 1\n')
    assert result.total_code_lines == 1


# ------------------------------- Dockerfile -------------------------------- #
def _docker(tmp_path, content):
    (tmp_path / "Dockerfile").write_text(content, encoding="utf-8")
    result = Analyzer().analyze(str(tmp_path))
    return [(v.rule_id, v.line) for v in result.violations]


def test_multistage_only_checks_final_image(tmp_path):
    assert _docker(tmp_path, (
        "FROM --platform=linux/amd64 golang:1.22 AS build\n"
        "RUN pip install x\n"
        "FROM build AS test\n"
        "FROM scratch\n"
        "COPY --from=build /app /app\n"
    )) == []


def test_line_continuations(tmp_path):
    found = _docker(tmp_path, (
        "FROM debian:12-slim\n"
        "RUN pip install \\\n    --no-cache-dir x\n"
        "RUN echo a && \\\n    # nota\n    apt-get install y\n"
    ))
    assert found == [("GC082", 4)]


def test_single_named_stage_is_not_multistage(tmp_path):
    assert ("GC081", 1) in _docker(tmp_path, "FROM python:3.12-slim AS app\n")


# ------------------------------- dipendenze -------------------------------- #
def test_requirements_options_urls_and_markers(tmp_path):
    (tmp_path / "requirements.txt").write_text(
        "-r base.txt\n-e .\npkg @ https://x/y.whl\nflask>=2  # nota\n"
        "tomli; python_version < '3.11'\n", encoding="utf-8")
    result = Analyzer().analyze(str(tmp_path))
    assert [(v.rule_id, v.line) for v in result.violations] == [("GC052", 5)]


def test_nested_pyproject_dependencies(tmp_path):
    (tmp_path / "svc").mkdir()
    (tmp_path / "svc" / "pyproject.toml").write_text(
        '[project]\nname = "torch-app"\ndependencies = [\n  "torch",\n]\n', encoding="utf-8")
    result = Analyzer().analyze(str(tmp_path))
    if not result.violations:
        pytest.importorskip("tomllib")
    assert {(v.rule_id, v.path, v.line) for v in result.violations} == {
        ("GC051", "svc/pyproject.toml", 4), ("GC052", "svc/pyproject.toml", 4)}


# ------------------------------ file di test ------------------------------- #
@pytest.mark.parametrize("path, expected", [
    ("tests/a.py", True), ("src/test_a.py", True), ("a/b.spec.ts", True),
    ("src/FooTest.java", True), ("pkg/a_test.go", True),
    ("src/latest.py", False), ("contest/a.py", False), ("src/testing.py", False),
])
def test_is_test_path(path, expected):
    assert is_test_path(path) is expected


def test_tests_excluded_by_default(tmp_path):
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "a.py").write_text("print('x')\n", encoding="utf-8")
    (tmp_path / "app.py").write_text("x = 1\n", encoding="utf-8")
    result = Analyzer().analyze(str(tmp_path))
    assert (result.violations, result.skipped_test_files, result.total_code_lines) == ([], 1, 1)
    assert Analyzer(include_tests=True).analyze(str(tmp_path)).violations
    (tmp_path / ".greenindex.toml").write_text(
        "[greenindex]\ninclude_tests = true\n", encoding="utf-8")
    assert Analyzer().analyze(str(tmp_path)).violations


# ------------------------------- robustezza -------------------------------- #
def test_symlinks_are_not_followed(tmp_path):
    secret = tmp_path / "secret.py"
    secret.write_text("print('segreto')\n", encoding="utf-8")
    repo = tmp_path / "repo"
    repo.mkdir()
    try:
        (repo / "link.py").symlink_to(secret)
    except OSError:
        pytest.skip("symlink non disponibili")
    assert Analyzer().analyze(str(repo)).files == []


def test_missing_path_fails_the_gate(tmp_path, capsys):
    assert main(["analyze", str(tmp_path / "refuso"), "--min-score", "70"]) == 2
    assert "inesistente" in capsys.readouterr().err


def test_git_target_cannot_inject_options(monkeypatch):
    seen = {}
    monkeypatch.setattr("greenindex.cli.subprocess.run",
                        lambda cmd, **kw: seen.setdefault("cmd", cmd))
    main(["analyze", "--quiet", "--", "--upload-pack=touch x;.git"])
    assert seen["cmd"].index("--") < seen["cmd"].index("--upload-pack=touch x;.git")
