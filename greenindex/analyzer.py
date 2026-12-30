"""Scansione del repository e rilevamento delle violazioni.

L'analizzatore cammina nell'albero del repository, rileva il linguaggio di
ogni file ed esegue tre famiglie di rilevatori:

* rilevatori basati su regex (riga per riga, sul sorgente senza commenti);
* rilevatori basati su AST per Python (alta precisione);
* uno scanner strutturale di cicli annidati per i linguaggi C-like;
* scansioni a livello di repository (dipendenze, asset binari, Dockerfile).
"""

from __future__ import annotations

import ast
import fnmatch
import json
import os
import re
import warnings
from bisect import bisect_right
from dataclasses import dataclass, field
from typing import Dict, Iterable, List, Optional, Tuple

from .config import load_config, parse_toml
from .jsloops import find_repeated_calls
from .rules import DEFAULT_RULES, Rule, Violation, rules_by_id
from .suppress import parse_suppressions
from .textutils import (
    C_LIKE,
    CODE_LANGUAGES,
    count_code_lines,
    detect_language,
    mask_code,
    string_spans,
    strip_comments,
)

# Directory che non vanno mai analizzate.
DEFAULT_IGNORED_DIRS = {
    ".git", ".hg", ".svn", "node_modules", "bower_components",
    "venv", ".venv", "env", ".env", "__pycache__", ".mypy_cache",
    ".pytest_cache", ".ruff_cache", ".tox", "dist", "build", "out",
    ".next", ".nuxt", "target", "vendor", ".idea", ".vscode",
    "coverage", ".gradle", "Pods", ".terraform", "site-packages",
}

# Estensioni di asset binari considerate dalla regola GC070.
IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".gif", ".bmp", ".tiff", ".ico", ".psd"}
MEDIA_EXTS = {".mp4", ".mov", ".avi", ".webm", ".mp3", ".wav", ".zip", ".tar", ".gz"}

# Soglie per gli asset (in byte).
IMAGE_SIZE_LIMIT = 500 * 1024       # 500 KB
MEDIA_SIZE_LIMIT = 2 * 1024 * 1024  # 2 MB

# Asset di testo minificabili (regola GC072).
MINIFIABLE_EXTS = {".js", ".mjs", ".cjs", ".css"}
MINIFIABLE_SIZE_LIMIT = 150 * 1024  # 150 KB

# Limite di dimensione dei file di testo analizzati (evita file generati enormi).
MAX_TEXT_FILE_BYTES = 2 * 1024 * 1024

# Codice di test: non gira in produzione, quindi di default non pesa sul KPI.
_TEST_DIRS = {"test", "tests", "__tests__", "spec", "testdata"}
_TEST_FILE_RE = re.compile(
    r"^(test_.*\.py|conftest\.py|.*_test\.(py|go|rb|c|cc|cpp|rs)|.*_spec\.rb"
    r"|.*\.(test|spec)\.[cm]?[jt]sx?|.*(?:Test|Tests)\.(java|kt|cs|scala|swift|php))$"
)


def is_test_path(rel: str) -> bool:
    """Vero se il path (relativo alla root analizzata) è codice di test."""
    *dirs, name = rel.replace(os.sep, "/").split("/")
    return any(d.lower() in _TEST_DIRS for d in dirs) or bool(_TEST_FILE_RE.match(name))


# Dipendenze considerate "pesanti" e relativa nota.
HEAVY_DEPENDENCIES = {
    "tensorflow": "framework ML molto grande (centinaia di MB)",
    "torch": "framework ML molto grande",
    "pytorch": "framework ML molto grande",
    "selenium": "avvia un browser completo: alto consumo di RAM/CPU",
    "puppeteer": "scarica ed esegue Chromium (centinaia di MB)",
    "playwright": "scarica più browser completi",
    "electron": "include un intero runtime Chromium",
    "moment": "libreria date pesante; preferisci date-fns/Luxon o l'API nativa",
    "pandas": "potente ma con footprint di memoria elevato per usi semplici",
    "scipy": "libreria scientifica di grandi dimensioni",
    "opencv-python": "libreria di computer vision di grandi dimensioni",
    "lodash": "spesso sostituibile con metodi nativi di Array/Object",
}


@dataclass
class FileStat:
    path: str
    language: Optional[str]
    code_lines: int
    bytes: int


@dataclass
class AnalysisResult:
    """Risultato dell'analisi di un repository."""

    root: str
    violations: List[Violation] = field(default_factory=list)
    files: List[FileStat] = field(default_factory=list)
    rules: List[Rule] = field(default_factory=lambda: list(DEFAULT_RULES))
    errors: List[str] = field(default_factory=list)
    # File di test esclusi dal punteggio (vedi `include_tests`).
    skipped_test_files: int = 0

    # --- statistiche aggregate ------------------------------------------- #
    @property
    def total_files(self) -> int:
        return len(self.files)

    @property
    def code_files(self) -> int:
        return sum(1 for f in self.files if f.language in CODE_LANGUAGES)

    @property
    def total_code_lines(self) -> int:
        return sum(f.code_lines for f in self.files if f.language in CODE_LANGUAGES)

    @property
    def language_breakdown(self) -> Dict[str, int]:
        out: Dict[str, int] = {}
        for f in self.files:
            if f.language:
                out[f.language] = out.get(f.language, 0) + f.code_lines
        return dict(sorted(out.items(), key=lambda kv: kv[1], reverse=True))


# --------------------------------------------------------------------------- #
# Rilevatore AST per Python.
# --------------------------------------------------------------------------- #
class _PythonAstDetector(ast.NodeVisitor):
    """Rileva anti-pattern Python tramite analisi dell'AST."""

    # Nomi di moduli/funzioni che indicano una chiamata di rete.
    NETWORK_CALLERS = {"requests", "httpx", "urllib", "urllib2", "aiohttp", "http"}
    NETWORK_METHODS = {"get", "post", "put", "delete", "patch", "head", "request", "urlopen"}
    # Indizi di query al database (ORM o driver).
    QUERY_METHODS = {
        "execute", "executemany", "query", "filter", "filter_by", "get",
        "first", "all", "find", "find_one", "aggregate",
    }
    QUERY_ATTR_HINTS = {"objects", "session", "cursor", "db", "query"}
    # Metodi del modulo re considerati nella regola GC004.
    RE_METHODS = {"compile", "search", "match", "fullmatch", "sub", "subn",
                  "findall", "finditer", "split"}
    # Decoratori che indicano memoizzazione (regola GC009).
    CACHE_DECORATORS = {"lru_cache", "cache", "cached", "cached_property", "memoize"}

    def __init__(self, path: str, enabled: set):
        self.path = path
        self.enabled = enabled
        self.violations: List[Violation] = []
        self._loop_depth = 0
        # Per ogni ciclo aperto: le variabili di iterazione, oppure None se il
        # ciclo scorre una sequenza letterale (numero di giri costante).
        self._loop_targets: List[Optional[set]] = []
        # Stack del contesto funzione: True se la funzione corrente è async.
        self._func_async_stack: List[bool] = []
        # Funzioni aperte: [nome, numero di chiamate a se stessa].
        self._open_functions: List[list] = []

    # -- helper ----------------------------------------------------------- #
    def _add(self, rule_id: str, node: ast.AST, message: str) -> None:
        if rule_id not in self.enabled:
            return
        self.violations.append(
            Violation(
                rule_id=rule_id,
                path=self.path,
                line=getattr(node, "lineno", 0),
                column=getattr(node, "col_offset", 0),
                message=message,
            )
        )

    @staticmethod
    def _call_name(node: ast.Call) -> Tuple[str, str]:
        """Restituisce (root, attr) per una chiamata, es. requests.get -> (requests, get)."""
        func = node.func
        if isinstance(func, ast.Attribute):
            attr = func.attr
            value = func.value
            if isinstance(value, ast.Name):
                return value.id, attr
            if isinstance(value, ast.Attribute):
                return value.attr, attr
            return "", attr
        if isinstance(func, ast.Name):
            return "", func.id
        return "", ""

    # -- visita dei cicli ------------------------------------------------- #
    def _visit_for(self, node: ast.AST) -> None:
        # L'iterabile è valutato una sola volta, PRIMA di entrare nel ciclo.
        self.visit(node.iter)
        self.visit(node.target)
        constant = isinstance(node.iter, (ast.List, ast.Tuple, ast.Set))
        if not constant and not self._walks_outer_item(node.iter):
            self._check_nested(node)
        self._visit_loop_body(node, None if constant else _names(node.target))

    visit_For = _visit_for
    visit_AsyncFor = _visit_for

    def visit_While(self, node: ast.While) -> None:
        self._check_nested(node)
        # Polling: while True con sleep al suo interno.
        if self._is_true_constant(node.test) and self._contains_sleep(node):
            self._add(
                "GC003", node,
                "Ciclo 'while True' con sleep: risvegli periodici della CPU.",
            )
        self._loop_depth += 1
        self.visit(node.test)  # la condizione è rivalutata a ogni giro
        self._loop_depth -= 1
        self._visit_loop_body(node, set())

    def _check_nested(self, node: ast.AST) -> None:
        if any(targets is not None for targets in self._loop_targets):
            self._add(
                "GC001", node,
                "Ciclo annidato dentro un altro ciclo (complessità ≥ O(n²)).",
            )

    def _visit_loop_body(self, node: ast.AST, targets: Optional[set]) -> None:
        self._loop_depth += 1
        self._loop_targets.append(targets)
        for stmt in node.body:
            self.visit(stmt)
        self._loop_targets.pop()
        self._loop_depth -= 1
        for stmt in node.orelse:  # eseguito al più una volta
            self.visit(stmt)

    def _walks_outer_item(self, iterable: ast.AST) -> bool:
        """Vero se il ciclo scorre il contenuto dell'elemento esterno.

        `for riga in tabella: for cella in riga` visita ogni dato una volta
        sola: è lineare nella dimensione dei dati, non quadratico. Fa eccezione
        `range(i)`, che dipende dall'indice ma resta quadratico.
        """
        names = _names(iterable)
        if "range" in names:
            return False
        return any(targets and targets & names for targets in self._loop_targets)

    # -- comprehension: cicli a tutti gli effetti per ciò che ripetono ---- #
    def _visit_comprehension(self, node: ast.AST) -> None:
        first = node.generators[0]
        self.visit(first.iter)
        self._loop_depth += 1
        self._loop_targets.append(_names(first.target))
        for gen in node.generators:
            if gen is not first:
                self.visit(gen.iter)
                self._loop_targets[-1] |= _names(gen.target)
            for cond in gen.ifs:
                self.visit(cond)
        if isinstance(node, ast.DictComp):
            self.visit(node.key)
            self.visit(node.value)
        else:
            self.visit(node.elt)
        self._loop_targets.pop()
        self._loop_depth -= 1

    visit_ListComp = _visit_comprehension
    visit_SetComp = _visit_comprehension
    visit_GeneratorExp = _visit_comprehension
    visit_DictComp = _visit_comprehension

    @staticmethod
    def _is_true_constant(test: ast.AST) -> bool:
        return isinstance(test, ast.Constant) and test.value is True

    @staticmethod
    def _contains_sleep(node: ast.AST) -> bool:
        """Cerca una sleep() nel ciclo, escludendo i backoff dopo un errore."""
        pending = list(ast.iter_child_nodes(node))
        while pending:
            child = pending.pop()
            if isinstance(child, (ast.ExceptHandler, ast.FunctionDef,
                                  ast.AsyncFunctionDef, ast.Lambda)):
                continue
            if (isinstance(child, ast.Call) and isinstance(child.func, ast.Attribute)
                    and child.func.attr == "sleep"):
                return True
            pending.extend(ast.iter_child_nodes(child))
        return False

    # -- chiamate dentro i cicli ----------------------------------------- #
    def visit_Call(self, node: ast.Call) -> None:
        root, attr = self._call_name(node)

        if isinstance(node.func, ast.Name):
            for function in self._open_functions:
                if function[0] == attr:
                    function[1] += 1

        # GC005: time.sleep() bloccante dentro una funzione async.
        if (root == "time" and attr == "sleep"
                and self._func_async_stack and self._func_async_stack[-1]):
            self._add("GC005", node,
                      "time.sleep() dentro una funzione async: blocca l'event loop.")

        # GC012: list-comprehension materializzata in un'aggregazione.
        if (isinstance(node.func, ast.Name) and node.func.id in {"sum", "any", "all", "min", "max"}
                and node.args and isinstance(node.args[0], ast.ListComp)):
            self._add("GC012", node,
                      f"{node.func.id}([...]) crea una lista temporanea: usa un generatore.")

        if self._loop_depth > 0:
            # Chiamata di rete dentro un ciclo.
            if (root in self.NETWORK_CALLERS and attr in self.NETWORK_METHODS) or attr == "urlopen":
                self._add(
                    "GC020", node,
                    f"Chiamata di rete '{root + '.' if root else ''}{attr}' dentro un ciclo.",
                )
            # Query al DB dentro un ciclo (N+1).
            elif attr in self.QUERY_METHODS and (root in self.QUERY_ATTR_HINTS or root == ""):
                # Riduce i falsi positivi: 'get'/'all' generici senza contesto DB
                # vengono ignorati se non c'è un indizio di accesso ai dati.
                if attr in {"execute", "executemany"} or root in self.QUERY_ATTR_HINTS:
                    self._add(
                        "GC021", node,
                        f"Possibile query al DB ('{attr}') dentro un ciclo: pattern N+1.",
                    )

            # GC004: regex (ri)compilata dentro un ciclo.
            if (root == "re" and attr in self.RE_METHODS and node.args
                    and not self._walks_outer_item(node.args[0])):
                self._add("GC004", node,
                          f"re.{attr}() con pattern fisso dentro un ciclo: compilalo una volta fuori.")
            # GC007: ordinamento dentro un ciclo.
            if (isinstance(node.func, ast.Name) and node.func.id == "sorted") or attr == "sort":
                self._add("GC007", node,
                          "Ordinamento dentro un ciclo: riordina a ogni iterazione.")
            # GC013: copia profonda dentro un ciclo.
            if attr == "deepcopy":
                self._add("GC013", node,
                          "copy.deepcopy() dentro un ciclo: copie profonde ripetute.")

        self.generic_visit(node)

    # -- appartenenza a lista/tupla letterale in un ciclo (GC008) --------- #
    def visit_Compare(self, node: ast.Compare) -> None:
        if self._loop_depth > 0:
            for op, comp in zip(node.ops, node.comparators):
                if isinstance(op, (ast.In, ast.NotIn)) and isinstance(comp, (ast.List, ast.Tuple)):
                    self._add("GC008", node,
                              "Appartenenza a una lista/tupla letterale in un ciclo: usa un set.")
                    break
        self.generic_visit(node)

    # -- funzioni: ricorsione senza memoizzazione + contesto async -------- #
    def visit_FunctionDef(self, node: ast.AST) -> None:
        self._visit_function(node, is_async=False)

    def visit_AsyncFunctionDef(self, node: ast.AST) -> None:
        self._visit_function(node, is_async=True)

    def _visit_function(self, node: ast.AST, is_async: bool) -> None:
        self._open_functions.append([node.name, 0])
        self._func_async_stack.append(is_async)
        # Definire una funzione in un ciclo non ne esegue il corpo.
        depth, targets = self._loop_depth, self._loop_targets
        self._loop_depth, self._loop_targets = 0, []
        self.generic_visit(node)
        self._loop_depth, self._loop_targets = depth, targets
        self._func_async_stack.pop()
        self._check_recursion(node, self._open_functions.pop()[1])

    def _check_recursion(self, node: ast.AST, self_calls: int) -> None:
        if self_calls < 2:
            return
        for dec in getattr(node, "decorator_list", []):
            if self._decorator_name(dec) in self.CACHE_DECORATORS:
                return
        self._add("GC009", node,
                  f"La funzione ricorsiva '{node.name}' si richiama {self_calls} "
                  "volte senza memoizzazione.")

    @staticmethod
    def _decorator_name(dec: ast.AST) -> str:
        if isinstance(dec, ast.Call):
            dec = dec.func
        if isinstance(dec, ast.Attribute):
            return dec.attr
        if isinstance(dec, ast.Name):
            return dec.id
        return ""

    # -- concatenazione di stringhe in un ciclo --------------------------- #
    def visit_AugAssign(self, node: ast.AugAssign) -> None:
        if self._loop_depth > 0 and isinstance(node.op, ast.Add):
            if self._looks_like_string(node.value):
                self._add(
                    "GC002", node,
                    "Concatenazione di stringhe con += dentro un ciclo.",
                )
        self.generic_visit(node)

    @staticmethod
    def _looks_like_string(value: ast.AST) -> bool:
        if isinstance(value, ast.Constant) and isinstance(value.value, str):
            return True
        if isinstance(value, ast.JoinedStr):  # f-string
            return True
        if isinstance(value, ast.BinOp) and isinstance(value.op, ast.Add):
            return _PythonAstDetector._looks_like_string(value.left) or _PythonAstDetector._looks_like_string(value.right)
        return False

    # -- file aperti senza context manager -------------------------------- #
    def visit_With(self, node: ast.With) -> None:
        # Le open() usate qui come context manager sono "buone": le saltiamo
        # marcandole, poi visitiamo il resto.
        for item in node.items:
            self._mark_safe_open(item.context_expr)
        self.generic_visit(node)

    visit_AsyncWith = visit_With  # type: ignore[assignment]

    def visit_Return(self, node: ast.Return) -> None:
        # `return open(...)`: la chiusura spetta a chi riceve il file.
        if node.value is not None:
            self._mark_safe_open(node.value)
        self.generic_visit(node)

    def _mark_safe_open(self, expr: ast.AST) -> None:
        # Anche annidate: with contextlib.closing(open(...)), with foo(open(...)).
        for child in ast.walk(expr):
            if isinstance(child, ast.Call):
                setattr(child, "_gi_safe_open", True)

    def generic_visit(self, node: ast.AST) -> None:  # noqa: D401
        # Rileva open() non gestite da 'with'.
        if isinstance(node, ast.Call):
            func = node.func
            if isinstance(func, ast.Attribute) and func.attr == "close":
                self._mark_safe_open(func.value)  # open(...).close()
            if isinstance(func, ast.Name) and func.id == "open" and not getattr(node, "_gi_safe_open", False):
                self._add(
                    "GC011", node,
                    "open() senza 'with': la risorsa file potrebbe non essere chiusa.",
                )
        super().generic_visit(node)


def _names(node: ast.AST) -> set:
    return {n.id for n in ast.walk(node) if isinstance(n, ast.Name)}


# --------------------------------------------------------------------------- #
# Scanner di cicli annidati per linguaggi C-like.
# --------------------------------------------------------------------------- #
# Gli unici elementi che contano per la struttura: il resto viene saltato.
_CLIKE_TOKEN_RE = re.compile(r"[(){};\n]|\b(?:for|while|foreach)\b")


def detect_nested_loops_clike(masked: str) -> List[int]:
    """Trova i numeri di riga in cui un ciclo è annidato in un altro.

    Lavora sul sorgente "mascherato" (senza stringhe/commenti) usando un
    semplice automa basato sul conteggio delle parentesi graffe.
    """
    lines: List[int] = []
    stack: List[bool] = []  # per ogni blocco {}: True se è il corpo di un ciclo
    pending_loop = False     # abbiamo visto una keyword di ciclo in attesa del '{'
    paren_depth = 0
    line_no = 1

    for m in _CLIKE_TOKEN_RE.finditer(masked):
        token = m.group()
        if token == "\n":
            line_no += 1
        elif token == "(":
            paren_depth += 1
        elif token == ")":
            paren_depth = max(paren_depth - 1, 0)
        elif token == "{":
            is_loop_body = pending_loop and paren_depth == 0
            if is_loop_body and any(stack):
                lines.append(line_no)
            stack.append(is_loop_body)
            pending_loop = False
        elif token == "}":
            if stack:
                stack.pop()
        elif token == ";":
            # Fine istruzione: una keyword di ciclo senza blocco viene scartata.
            pending_loop = pending_loop and paren_depth > 0
        else:
            pending_loop = True

    return lines


# In Rust `impl Trait for Tipo {` non è un ciclo.
_RUST_IMPL_RE = re.compile(r"\bimpl\b[^{;]*")
_NOT_NEWLINE_RE = re.compile(r"[^\n]")


# --------------------------------------------------------------------------- #
# Sorgente preparato una sola volta e condiviso da tutti i rilevatori.
# --------------------------------------------------------------------------- #
# Tra due stringhe concatenate: spazi, `+`/`.`, `\\` e prefissi (f"", r"", $"").
_STRING_JOIN_RE = re.compile(r"[\s+.\\]*[rbfuRBFU$@]{0,2}")
# Limite alla ricerca della parentesi di chiusura di una chiamata.
_MAX_CALL_CHARS = 4000
_STRING_START_RE = re.compile(r"\s*[rRuU]?[\"']")


class _Source:
    """Viste di un file: originale, senza commenti, solo codice."""

    def __init__(self, text: str, language: Optional[str]):
        self.text = text
        self.language = language
        self.lines = text.splitlines()
        self.tree: Optional[ast.AST] = None
        self.syntax_error: Optional[str] = None
        self.cleaned = strip_comments(text, language)
        self.masked = mask_code(text, language)
        if language == "python":
            try:
                with warnings.catch_warnings():
                    # Gli avvisi del parser riguardano il codice altrui.
                    warnings.simplefilter("ignore")
                    self.tree = ast.parse(text)
            except (SyntaxError, ValueError, RecursionError) as exc:
                self.syntax_error = getattr(exc, "msg", None) or str(exc)
            else:
                self.cleaned = _blank_docstrings(self.cleaned, self.tree)
        self.cleaned_lines = self.cleaned.splitlines()
        self.masked_lines = self.masked.splitlines()
        self._line_starts: Optional[List[int]] = None
        self._strings: Optional[List[Tuple[int, int]]] = None

    @property
    def code_lines(self) -> int:
        """Righe di codice: esclude righe vuote, commenti e docstring."""
        return sum(1 for line in self.cleaned_lines if line.strip())

    def _starts(self) -> List[int]:
        if self._line_starts is None:
            starts = [0]
            for line in self.cleaned.splitlines(keepends=True):
                starts.append(starts[-1] + len(line))
            self._line_starts = starts
        return self._line_starts

    def _offset(self, line_idx: int, column: int) -> int:
        return self._starts()[line_idx] + column

    def position(self, offset: int) -> Tuple[int, int]:
        """(indice di riga, colonna) di una posizione nel sorgente."""
        idx = bisect_right(self._starts(), offset) - 1
        return idx, offset - self._starts()[idx]

    def context(self, scope: str, line_idx: int, column: int) -> str:
        """Testo in cui cercare `require_absent` a partire da un match."""
        if scope == "call":
            return self._call_text(self._offset(line_idx, column))
        if scope == "sql":
            return self._sql_text(self._offset(line_idx, column))
        return self.cleaned_lines[line_idx]

    def _call_text(self, start: int) -> str:
        depth = 0
        for i in range(start, min(len(self.masked), start + _MAX_CALL_CHARS)):
            ch = self.masked[i]
            if ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
                if depth <= 0:
                    return self.masked[start:i + 1]
        return self.masked[start:start + _MAX_CALL_CHARS]

    def _sql_text(self, start: int) -> str:
        if self.language == "sql":
            end = len(self.cleaned)
        else:
            # La query è la stringa che contiene il match, più quelle
            # concatenate subito dopo.
            if self._strings is None:
                self._strings = string_spans(self.text, self.language)
            i = bisect_right(self._strings, (start, len(self.text))) - 1
            if i < 0 or self._strings[i][1] <= start:
                eol = self.cleaned.find("\n", start)
                return self.cleaned[start:eol if eol >= 0 else None]
            end = self._strings[i][1]
            for nxt_start, nxt_end in self._strings[i + 1:]:
                if not _STRING_JOIN_RE.fullmatch(self.text, end, nxt_start):
                    break
                end = nxt_end
        return self.cleaned[start:end].split(";", 1)[0]


def _statements(tree: ast.AST) -> Iterable[ast.AST]:
    """Tutte le istruzioni, senza scendere nelle espressioni (molto più numerose)."""
    pending = [tree]
    while pending:
        node = pending.pop()
        yield node
        for name in ("body", "orelse", "finalbody", "handlers", "cases"):
            children = getattr(node, name, None)
            if isinstance(children, list):
                pending.extend(children)


def _blank_docstrings(cleaned: str, tree: ast.AST) -> str:
    """Svuota docstring e stringhe usate come commento (non sono codice)."""
    lines = cleaned.splitlines(keepends=True)
    for node in _statements(tree):
        if (isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant)
                and isinstance(node.value.value, str)):
            end = getattr(node, "end_lineno", None) or node.lineno
            first = node.lineno - 1
            if not _STRING_START_RE.match(lines[first]):
                first += 1  # sulla prima riga c'è anche del codice
            for idx, line in enumerate(lines[first:end], first):
                body = line.rstrip("\r\n")
                lines[idx] = " " * len(body) + line[len(body):]
    return "".join(lines)


# Regex usate riga per riga nei loop di scansione: precompilate (cfr. GC004).
_PIP_INSTALL_RE = re.compile(r"\bpip3?\s+install\b")
_APT_INSTALL_RE = re.compile(r"\bapt(-get)?\s+install\b")
_DOCKER_BUILD_IMAGE_RE = re.compile(
    r"\b(node|python|golang|maven|gradle|openjdk|rust|ruby)\b", re.IGNORECASE)
_ARCHIVE_EXT_RE = re.compile(r"\.(tar|tgz|gz|bz2|xz|zip)\b", re.IGNORECASE)
_REQ_NAME_SPLIT_RE = re.compile(r"[=<>!~\[ ;#@(]")
# Commento o environment marker in coda a un requisito.
_REQ_TAIL_RE = re.compile(r"\s#|;")
_VERSION_PIN_RE = re.compile(r"(==|~=|>=|<=|>|<|===)")


# --------------------------------------------------------------------------- #
# Analyzer principale.
# --------------------------------------------------------------------------- #
class Analyzer:
    """Analizza un repository applicando un insieme di regole."""

    def __init__(self, rules: Optional[List[Rule]] = None,
                 ignored_dirs: Optional[set] = None,
                 disabled: Optional[Iterable[str]] = None,
                 exclude: Optional[List[str]] = None,
                 use_repo_config: bool = True,
                 include_tests: bool = False):
        self.rules = list(rules) if rules is not None else list(DEFAULT_RULES)
        self.rules_by_id = rules_by_id(self.rules)
        self.enabled_ids = set(self.rules_by_id)
        if disabled:
            self.enabled_ids -= {str(r).upper() for r in disabled}
        self.ignored_dirs = ignored_dirs or set(DEFAULT_IGNORED_DIRS)
        self._exclude_patterns = list(exclude) if exclude else []
        # Se True, analyze() legge anche .greenindex.toml nel repo analizzato.
        self.use_repo_config = use_repo_config
        # Se False il codice di test non concorre al punteggio.
        self.include_tests = include_tests

        # Pre-compila i pattern delle regole regex.
        self._compiled: Dict[str, re.Pattern] = {}
        self._absent: Dict[str, re.Pattern] = {}
        self._prefilter: Dict[str, re.Pattern] = {}
        for rule in self.rules:
            if rule.detector in {"regex", "dockerfile"} and rule.pattern:
                self._compiled[rule.id] = re.compile(rule.pattern, rule.flags)  # greenindex: ignore GC004 (questo È il loop di precompilazione)
                self._prefilter[rule.id] = re.compile(rule.pattern, rule.flags | re.MULTILINE)  # greenindex: ignore GC004 (precompilazione una tantum)
            if rule.require_absent:
                self._absent[rule.id] = re.compile(rule.require_absent, rule.flags)  # greenindex: ignore GC004 (precompilazione una tantum)

    # ------------------------------------------------------------------ #
    def analyze(self, root: str) -> AnalysisResult:
        root = os.path.abspath(root)
        result = AnalysisResult(root=root, rules=self.rules)
        if not os.path.exists(root):
            result.errors.append(f"Percorso inesistente: {root}")
            return result

        # Configurazione per-repository (.greenindex.toml / pyproject.toml).
        saved_enabled = self.enabled_ids
        saved_exclude = self._exclude_patterns
        include_tests = self.include_tests
        if self.use_repo_config:
            cfg = load_config(root)
            result.errors.extend(cfg.errors)
            if cfg.disable:
                self.enabled_ids = self.enabled_ids - cfg.disable
            if cfg.exclude:
                self._exclude_patterns = self._exclude_patterns + cfg.exclude
            include_tests = include_tests or cfg.include_tests

        try:
            if os.path.isfile(root):
                self._analyze_one_file(root, os.path.dirname(root) or ".", result)
                return result

            for dirpath, dirnames, filenames in os.walk(root):
                dirnames[:] = [
                    d for d in dirnames
                    if d not in self.ignored_dirs and not d.startswith(".")
                    and not self._is_excluded(self._rel(os.path.join(dirpath, d), root))
                ]
                for fname in filenames:
                    fpath = os.path.join(dirpath, fname)
                    rel = self._rel(fpath, root)
                    # I link simbolici possono puntare fuori dal repository (o a
                    # device e FIFO): in un repo non fidato non vanno seguiti.
                    if (os.path.islink(fpath) or not os.path.isfile(fpath)
                            or self._is_excluded(rel)):
                        continue
                    if not include_tests and is_test_path(rel):
                        result.skipped_test_files += 1
                        continue
                    self._analyze_one_file(fpath, root, result)

            return result
        finally:
            self.enabled_ids = saved_enabled
            self._exclude_patterns = saved_exclude

    # ------------------------------------------------------------------ #
    def _is_excluded(self, rel: str) -> bool:
        """Vero se il path relativo corrisponde a un pattern di esclusione."""
        if not self._exclude_patterns:
            return False
        rel_posix = rel.replace(os.sep, "/")
        for pattern in self._exclude_patterns:
            p = pattern.replace(os.sep, "/").rstrip("/")
            if not p:
                continue
            if (fnmatch.fnmatch(rel_posix, p)
                    or fnmatch.fnmatch(rel_posix, p + "/*")
                    or rel_posix.startswith(p + "/")):
                return True
        return False

    # ------------------------------------------------------------------ #
    def _rel(self, path: str, root: str) -> str:
        try:
            # Separatore uniforme: i fingerprint della baseline valgono su ogni OS.
            return os.path.relpath(path, root).replace(os.sep, "/")
        except ValueError:
            return path

    def _analyze_one_file(self, fpath: str, root: str, result: AnalysisResult) -> None:
        rel = self._rel(fpath, root)
        try:
            size = os.path.getsize(fpath)
        except OSError as exc:
            result.errors.append(f"{rel}: {exc}")
            return

        ext = os.path.splitext(fpath)[1].lower()
        language = detect_language(fpath)

        # GC072: bundle JS/CSS non minificato di grandi dimensioni.
        self._check_minifiable_asset(rel, os.path.basename(fpath), ext, size, result)

        # Asset binari -> regola GC070.
        if ext in IMAGE_EXTS or ext in MEDIA_EXTS:
            self._check_asset(fpath, rel, ext, size, result)
            result.files.append(FileStat(path=rel, language=None, code_lines=0, bytes=size))
            return

        # File di testo troppo grandi: registra le statistiche ma non analizza.
        if size > MAX_TEXT_FILE_BYTES:
            result.files.append(FileStat(path=rel, language=language, code_lines=0, bytes=size))
            return

        try:
            with open(fpath, "r", encoding="utf-8", errors="strict") as fh:
                source = fh.read()  # greenindex: ignore GC010 (dimensione già limitata da MAX_TEXT_FILE_BYTES)
        except (UnicodeDecodeError, OSError):
            # File binario o non leggibile: ignorato dall'analisi testuale.
            result.files.append(FileStat(path=rel, language=language, code_lines=0, bytes=size))
            return

        self._scan_text(rel, source, language, size, result)

    # ------------------------------------------------------------------ #
    def _scan_text(self, rel: str, source: str, language: Optional[str],
                   size: int, result: AnalysisResult) -> None:
        """Registra le statistiche ed esegue i rilevatori su un sorgente in memoria."""
        start = len(result.violations)
        if language is None:
            # Tipo sconosciuto: può comunque essere un manifest (requirements.txt).
            result.files.append(FileStat(path=rel, language=None,
                                          code_lines=count_code_lines(source), bytes=size))
        else:
            src = _Source(source, language)
            result.files.append(FileStat(path=rel, language=language,
                                          code_lines=src.code_lines, bytes=size))
            if language == "dockerfile":
                self._check_dockerfile(rel, source, result)
            self._apply_regex_rules(rel, src, result)
            self._check_nested_loops(rel, src, result)
            if language == "python":
                self._apply_python_ast(rel, src, result)
            elif language in ("javascript", "typescript"):
                self._check_js_calls_in_loops(rel, src, result)

        self._scan_manifest(rel, source, result)

        # Soppressioni inline (`greenindex: ignore`): filtra a posteriori le
        # violazioni appena raccolte, qualunque sia il detector che le ha prodotte.
        supp = parse_suppressions(source, language)
        if supp:
            result.violations[start:] = [
                v for v in result.violations[start:]
                if not supp.is_suppressed(v.line, v.rule_id)
            ]

    # ------------------------------------------------------------------ #
    def analyze_source(self, name: str, source: str,
                       language: Optional[str] = None) -> AnalysisResult:
        """Analizza un singolo sorgente fornito come stringa (no filesystem).

        Utile per analizzare uno snippet incollato (es. dashboard hosted).
        """
        result = AnalysisResult(root=name, rules=self.rules)
        if language is None:
            language = detect_language(name) or "python"
        size = len(source.encode("utf-8", "replace"))
        self._scan_text(name, source, language, size, result)
        return result

    # ------------------------------------------------------------------ #
    def _apply_regex_rules(self, rel: str, src: _Source, result: AnalysisResult) -> None:
        for rule in self.rules:
            if rule.detector != "regex" or rule.id not in self._compiled:
                continue
            if rule.id not in self.enabled_ids:
                continue
            if rule.languages and src.language not in rule.languages:
                continue
            pattern = self._compiled[rule.id]
            absent = self._absent.get(rule.id)
            # Filtro rapido: quasi nessuna regola compare in un dato file.
            if not self._prefilter[rule.id].search(src.masked if rule.code_only else src.cleaned):
                continue
            for idx, line in enumerate(src.masked_lines if rule.code_only else src.cleaned_lines):
                m = pattern.search(line)
                if not m:
                    continue
                if absent and absent.search(src.context(rule.absent_scope, idx, m.start())):
                    continue
                snippet = src.lines[idx].strip()
                result.violations.append(
                    Violation(
                        rule_id=rule.id,
                        path=rel,
                        line=idx + 1,
                        column=m.start() + 1,
                        snippet=snippet[:200],
                        message=rule.name,
                    )
                )

    # ------------------------------------------------------------------ #
    def _check_nested_loops(self, rel: str, src: _Source, result: AnalysisResult) -> None:
        if "GC001" not in self.enabled_ids:
            return
        # Python è gestito dall'AST; qui solo i linguaggi C-like.
        if src.language not in C_LIKE:
            return
        masked = src.masked
        if src.language == "rust":
            masked = _RUST_IMPL_RE.sub(lambda m: _NOT_NEWLINE_RE.sub(" ", m.group()), masked)
        for line_no in detect_nested_loops_clike(masked):
            snippet = src.lines[line_no - 1].strip() if 0 < line_no <= len(src.lines) else ""
            result.violations.append(
                Violation(
                    rule_id="GC001",
                    path=rel,
                    line=line_no,
                    snippet=snippet[:200],
                    message="Ciclo annidato dentro un altro ciclo.",
                )
            )

    # ------------------------------------------------------------------ #
    def _check_js_calls_in_loops(self, rel: str, src: _Source, result: AnalysisResult) -> None:
        if not ({"GC020", "GC021"} & self.enabled_ids):
            return
        messages = {
            "GC020": "Chiamata di rete '{}' dentro un ciclo.",
            "GC021": "Possibile query al DB ('{}') dentro un ciclo: pattern N+1.",
        }
        for rule_id, offset, call in find_repeated_calls(src.masked):
            if rule_id not in self.enabled_ids:
                continue
            idx, column = src.position(offset)
            result.violations.append(
                Violation(
                    rule_id=rule_id,
                    path=rel,
                    line=idx + 1,
                    column=column + 1,
                    snippet=src.lines[idx].strip()[:200],
                    message=messages[rule_id].format(call),
                )
            )

    # ------------------------------------------------------------------ #
    def _apply_python_ast(self, rel: str, src: _Source, result: AnalysisResult) -> None:
        if src.tree is None:
            result.errors.append(f"{rel}: errore di sintassi Python ({src.syntax_error})")
            return
        detector = _PythonAstDetector(rel, self.enabled_ids)
        detector.visit(src.tree)
        # Aggiunge lo snippet alle violazioni AST.
        for v in detector.violations:
            if 0 < v.line <= len(src.lines):
                v.snippet = src.lines[v.line - 1].strip()[:200]
        result.violations.extend(detector.violations)

    # ------------------------------------------------------------------ #
    def _check_dockerfile(self, rel: str, source: str, result: AnalysisResult) -> None:
        instructions = _docker_instructions(source)
        froms = [(n, text) for n, text in instructions if text.upper().startswith("FROM ")]
        if not froms:
            return
        heavy_names = {"node", "python", "golang", "go", "openjdk", "ruby",
                       "php", "debian", "ubuntu", "maven", "gradle", "rust"}
        # Solo lo stage finale viene distribuito: gli altri restano in build.
        final_from_line = froms[-1][0]
        pip_no_cache = "PIP_NO_CACHE_DIR" in source
        stages = set()

        def add(line_no: int, text: str, rule_id: str, message: str) -> None:
            if rule_id in self.enabled_ids:
                self._dock_add(result, rel, line_no, text, rule_id, message)

        for line_no, text in instructions:
            upper = text.upper()
            is_final = line_no >= final_from_line
            if upper.startswith("FROM "):
                # Scarta le opzioni (es. --platform=linux/amd64).
                parts = [p for p in text.split()[1:] if not p.startswith("--")]
                image = parts[0] if parts else ""
                is_stage_ref = image.lower() in stages or image.lower() == "scratch"
                if len(parts) >= 3 and parts[1].upper() == "AS":
                    stages.add(parts[2].lower())
                if is_stage_ref or "$" in image:
                    continue
                name, _, tag = image.split("@")[0].split("/")[-1].lower().partition(":")
                if "@" not in image and (not tag or tag == "latest"):
                    add(line_no, text, "GC080", "Immagine base senza tag fissato (:latest).")
                if is_final and name in heavy_names and "slim" not in tag and "alpine" not in tag:
                    add(line_no, text, "GC083",
                        "Immagine base non-slim: preferisci una variante -slim/-alpine.")
            elif upper.startswith("RUN ") and is_final:
                if (_PIP_INSTALL_RE.search(text) and "--no-cache-dir" not in text
                        and not pip_no_cache):
                    add(line_no, text, "GC082",
                        "pip install senza --no-cache-dir: cache inutile nell'immagine.")
                elif _APT_INSTALL_RE.search(text) and "--no-install-recommends" not in text:
                    add(line_no, text, "GC082",
                        "apt install senza --no-install-recommends: pacchetti superflui.")
            elif upper.startswith("ADD "):
                if "http" not in text.lower() and not _ARCHIVE_EXT_RE.search(text):
                    add(line_no, text, "GC084", "ADD per file locali: preferisci COPY.")

        # GC081: nessuna multi-stage build su base "pesante".
        if len(froms) == 1 and _DOCKER_BUILD_IMAGE_RE.search(froms[0][1]):
            add(froms[0][0], froms[0][1], "GC081",
                "Dockerfile senza multi-stage build su immagine di build pesante.")

    def _dock_add(self, result: AnalysisResult, rel: str, line_no: int,
                  line: str, rule_id: str, message: str) -> None:
        result.violations.append(
            Violation(rule_id=rule_id, path=rel, line=line_no,
                      snippet=line[:200], message=message)
        )

    # ------------------------------------------------------------------ #
    def _check_minifiable_asset(self, rel: str, fname: str, ext: str, size: int,
                                result: AnalysisResult) -> None:
        if "GC072" not in self.enabled_ids:
            return
        if (ext in MINIFIABLE_EXTS and ".min." not in fname.lower()
                and size > MINIFIABLE_SIZE_LIMIT):
            result.violations.append(
                Violation(
                    rule_id="GC072",
                    path=rel,
                    line=0,
                    snippet=f"{ext} • {_human_size(size)}",
                    message=f"Asset JS/CSS non minificato di {_human_size(size)}.",
                    extra={"bytes": str(size)},
                )
            )

    # ------------------------------------------------------------------ #
    def _check_asset(self, fpath: str, rel: str, ext: str, size: int,
                     result: AnalysisResult) -> None:
        if "GC070" not in self.enabled_ids:
            return
        limit = IMAGE_SIZE_LIMIT if ext in IMAGE_EXTS else MEDIA_SIZE_LIMIT
        if size > limit:
            result.violations.append(
                Violation(
                    rule_id="GC070",
                    path=rel,
                    line=0,
                    snippet=f"{ext} • {_human_size(size)}",
                    message=f"Asset di {_human_size(size)} (soglia {_human_size(limit)}).",
                    extra={"bytes": str(size)},
                )
            )

    # ------------------------------------------------------------------ #
    def _scan_manifest(self, rel: str, source: str, result: AnalysisResult) -> None:
        """Dipendenze dichiarate in requirements*.txt, package.json, pyproject.toml."""
        name = rel.rsplit("/", 1)[-1].lower()
        if name.startswith("requirements") and name.endswith(".txt"):
            self._scan_requirements(rel, source, result)
        elif name == "package.json":
            self._scan_package_json(rel, source, result)
        elif name == "pyproject.toml":
            self._scan_pyproject(rel, source, result)

    def _add_dependency(self, result: AnalysisResult, rel: str, line: int, snippet: str,
                        name: str, unpinned: str = "") -> None:
        """Applica GC051/GC052 a una dipendenza; `unpinned` spiega il vincolo assente."""
        found = []
        if name in HEAVY_DEPENDENCIES:
            found.append(("GC051", f"Dipendenza pesante '{name}': {HEAVY_DEPENDENCIES[name]}."))
        if unpinned:
            found.append(("GC052", f"Dipendenza '{name}' {unpinned}."))
        result.violations.extend(
            Violation(rule_id=rule_id, path=rel, line=line,
                      snippet=snippet[:200], message=message)
            for rule_id, message in found if rule_id in self.enabled_ids
        )

    def _scan_requirements(self, rel: str, source: str, result: AnalysisResult) -> None:
        for idx, raw in enumerate(source.splitlines()):
            line = raw.strip()
            # Salta commenti e opzioni di pip (-r, -e, --index-url, ...).
            if line and not line.startswith(("#", "-")):
                name, unpinned = _parse_requirement(line)
                self._add_dependency(result, rel, idx + 1, line, name, unpinned)

    def _scan_pyproject(self, rel: str, source: str, result: AnalysisResult) -> None:
        project = (parse_toml(source) or {}).get("project")
        if not isinstance(project, dict):
            return
        requirements = list(project.get("dependencies") or [])
        for group in (project.get("optional-dependencies") or {}).values():
            requirements.extend(group)
        lines = source.splitlines()
        for req in map(str, requirements):
            line_no, snippet = next(
                ((i, text.strip()) for i, text in enumerate(lines, 1)
                 if f'"{req}"' in text or f"'{req}'" in text), (0, req))
            name, unpinned = _parse_requirement(req)
            self._add_dependency(result, rel, line_no, snippet, name, unpinned)

    def _scan_package_json(self, rel: str, source: str, result: AnalysisResult) -> None:
        try:
            manifest = json.loads(source)
        except json.JSONDecodeError:
            return
        if not isinstance(manifest, dict):
            return
        lines = source.splitlines()
        for section in ("dependencies", "devDependencies",
                        "peerDependencies", "optionalDependencies"):
            deps = manifest.get(section)
            if not isinstance(deps, dict):
                continue
            for name, raw_version in deps.items():
                version = str(raw_version).strip().lower()
                loose = version in {"*", "x", "latest"} or version.endswith(".x")
                line_no, snippet = _find_manifest_dependency_line(lines, name)
                self._add_dependency(
                    result, rel, line_no, snippet, str(name).lower(),
                    f"con versione non vincolata ({version})" if loose else "")


def _parse_requirement(requirement: str) -> Tuple[str, str]:
    """Nome e motivo del vincolo assente ("" se vincolato) di un requisito PEP 508."""
    spec = _REQ_TAIL_RE.split(requirement, maxsplit=1)[0].strip()
    name = _REQ_NAME_SPLIT_RE.split(spec, maxsplit=1)[0].strip().lower()
    pinned = "@" in spec or "://" in spec or _VERSION_PIN_RE.search(spec)
    return name, "" if pinned else "senza vincolo di versione"


def _docker_instructions(source: str) -> List[Tuple[int, str]]:
    """Istruzioni di un Dockerfile, con le righe continuate da `\\` riunite."""
    out: List[Tuple[int, str]] = []
    parts: List[str] = []
    start = 0
    for idx, raw in enumerate(source.splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if not parts:
            start = idx
        if line.endswith("\\"):
            parts.append(line[:-1].strip())
            continue
        parts.append(line)
        out.append((start, " ".join(parts)))
        parts = []
    if parts:
        out.append((start, " ".join(parts)))
    return out


def _find_manifest_dependency_line(lines: List[str], name: str) -> Tuple[int, str]:
    pattern = re.compile(r'\s*"' + re.escape(str(name)) + r'"\s*:')
    for idx, line in enumerate(lines):
        if pattern.match(line):
            return idx + 1, line.strip()
    return 0, str(name)


def _human_size(num: int) -> str:
    size = float(num)
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024 or unit == "GB":
            return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024
    return f"{size:.1f} GB"
