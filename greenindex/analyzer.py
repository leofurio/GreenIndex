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
from dataclasses import dataclass, field
from typing import Dict, Iterable, List, Optional, Tuple

from .config import load_config
from .rules import DEFAULT_RULES, Rule, Violation, rules_by_id
from .suppress import parse_suppressions
from .textutils import (
    C_LIKE,
    CODE_LANGUAGES,
    count_code_lines,
    detect_language,
    mask_code,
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
        "first", "all", "fetchone", "fetchall", "find", "find_one", "aggregate",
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
        # Stack del contesto funzione: True se la funzione corrente è async.
        self._func_async_stack: List[bool] = []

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
    def _visit_loop(self, node: ast.AST) -> None:
        if self._loop_depth >= 1:
            self._add(
                "GC001", node,
                "Ciclo annidato dentro un altro ciclo (complessità ≥ O(n²)).",
            )
        # Busy-wait: while True con time.sleep al suo interno.
        if isinstance(node, ast.While) and self._is_true_constant(node.test):
            if self._contains_sleep(node):
                self._add(
                    "GC003", node,
                    "Ciclo 'while True' con sleep: polling attivo della CPU.",
                )
        self._loop_depth += 1
        self.generic_visit(node)
        self._loop_depth -= 1

    visit_For = _visit_loop
    visit_AsyncFor = _visit_loop
    visit_While = _visit_loop

    @staticmethod
    def _is_true_constant(test: ast.AST) -> bool:
        return isinstance(test, ast.Constant) and test.value is True

    @staticmethod
    def _contains_sleep(node: ast.AST) -> bool:
        for child in ast.walk(node):
            if isinstance(child, ast.Call):
                func = child.func
                if isinstance(func, ast.Attribute) and func.attr == "sleep":
                    return True
        return False

    # -- chiamate dentro i cicli ----------------------------------------- #
    def visit_Call(self, node: ast.Call) -> None:
        root, attr = self._call_name(node)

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
        elif attr == "join" and node.args and isinstance(node.args[0], ast.ListComp):
            self._add("GC012", node,
                      "''.join([...]) crea una lista temporanea: usa un generatore.")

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
                if attr in {"execute", "executemany", "fetchone", "fetchall"} or root in self.QUERY_ATTR_HINTS:
                    self._add(
                        "GC021", node,
                        f"Possibile query al DB ('{attr}') dentro un ciclo: pattern N+1.",
                    )

            # GC004: regex (ri)compilata dentro un ciclo.
            if root == "re" and attr in self.RE_METHODS:
                self._add("GC004", node,
                          f"re.{attr}() dentro un ciclo ricompila il pattern a ogni iterazione.")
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
        self._check_recursion(node)
        self._func_async_stack.append(is_async)
        self.generic_visit(node)
        self._func_async_stack.pop()

    def _check_recursion(self, node: ast.AST) -> None:
        if "GC009" not in self.enabled:
            return
        for dec in getattr(node, "decorator_list", []):
            if self._decorator_name(dec) in self.CACHE_DECORATORS:
                return
        name = getattr(node, "name", "")
        self_calls = 0
        for child in ast.walk(node):
            if (isinstance(child, ast.Call) and isinstance(child.func, ast.Name)
                    and child.func.id == name):
                self_calls += 1
        if self_calls >= 2:
            self._add("GC009", node,
                      f"La funzione ricorsiva '{name}' si richiama {self_calls} "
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

    def _mark_safe_open(self, expr: ast.AST) -> None:
        if isinstance(expr, ast.Call):
            setattr(expr, "_gi_safe_open", True)

    def generic_visit(self, node: ast.AST) -> None:  # noqa: D401
        # Rileva open() non gestite da 'with'.
        if isinstance(node, ast.Call):
            func = node.func
            if isinstance(func, ast.Name) and func.id == "open" and not getattr(node, "_gi_safe_open", False):
                self._add(
                    "GC011", node,
                    "open() senza 'with': la risorsa file potrebbe non essere chiusa.",
                )
        super().generic_visit(node)


# --------------------------------------------------------------------------- #
# Scanner di cicli annidati per linguaggi C-like.
# --------------------------------------------------------------------------- #
_CLIKE_LOOP_RE = re.compile(r"\b(for|while|foreach)\b")


def detect_nested_loops_clike(masked: str) -> List[int]:
    """Trova i numeri di riga in cui un ciclo è annidato in un altro.

    Lavora sul sorgente "mascherato" (senza stringhe/commenti) usando un
    semplice automa basato sul conteggio delle parentesi graffe.
    """
    lines: List[int] = []
    stack: List[bool] = []  # per ogni blocco {}: True se è il corpo di un ciclo
    pending_loop = False     # abbiamo visto una keyword di ciclo in attesa del '{'
    paren_depth = 0
    i = 0
    n = len(masked)
    line_no = 1

    # Pre-individua le posizioni delle keyword di ciclo.
    loop_positions = {m.start() for m in _CLIKE_LOOP_RE.finditer(masked)}

    while i < n:
        ch = masked[i]
        if ch == "\n":
            line_no += 1
            i += 1
            continue
        if i in loop_positions:
            pending_loop = True
        if ch == "(":
            paren_depth += 1
        elif ch == ")":
            if paren_depth > 0:
                paren_depth -= 1
        elif ch == "{":
            is_loop_body = pending_loop and paren_depth == 0
            if is_loop_body and any(stack):
                lines.append(line_no)
            stack.append(is_loop_body)
            pending_loop = False
        elif ch == "}":
            if stack:
                stack.pop()
        elif ch == ";" and paren_depth == 0:
            # Fine istruzione: una keyword di ciclo senza blocco viene scartata.
            pending_loop = False
        i += 1

    return lines


# Regex usate riga per riga nei loop di scansione: precompilate (cfr. GC004).
_DOCKER_STAGE_RE = re.compile(r"\bAS\b", re.IGNORECASE)
_PIP_INSTALL_RE = re.compile(r"\bpip3?\s+install\b")
_APT_INSTALL_RE = re.compile(r"\bapt(-get)?\s+install\b")
_ARCHIVE_EXT_RE = re.compile(r"\.(tar|tgz|gz|bz2|xz|zip)\b", re.IGNORECASE)
_REQ_NAME_SPLIT_RE = re.compile(r"[=<>!~\[ ;#]")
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
                 use_repo_config: bool = True):
        self.rules = list(rules) if rules is not None else list(DEFAULT_RULES)
        self.rules_by_id = rules_by_id(self.rules)
        self.enabled_ids = set(self.rules_by_id)
        if disabled:
            self.enabled_ids -= {str(r).upper() for r in disabled}
        self.ignored_dirs = ignored_dirs or set(DEFAULT_IGNORED_DIRS)
        self._exclude_patterns = list(exclude) if exclude else []
        # Se True, analyze() legge anche .greenindex.toml nel repo analizzato.
        self.use_repo_config = use_repo_config

        # Pre-compila i pattern delle regole regex.
        self._compiled: Dict[str, re.Pattern] = {}
        self._absent: Dict[str, re.Pattern] = {}
        for rule in self.rules:
            if rule.detector in {"regex", "dockerfile"} and rule.pattern:
                self._compiled[rule.id] = re.compile(rule.pattern, rule.flags)  # greenindex: ignore GC004 (questo È il loop di precompilazione)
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
        if self.use_repo_config:
            cfg = load_config(root)
            result.errors.extend(cfg.errors)
            if cfg.disable:
                self.enabled_ids = self.enabled_ids - cfg.disable
            if cfg.exclude:
                self._exclude_patterns = self._exclude_patterns + cfg.exclude

        try:
            if os.path.isfile(root):
                self._analyze_one_file(root, os.path.dirname(root) or ".", result)
                self._scan_dependencies(os.path.dirname(root) or ".", result)
                return result

            for dirpath, dirnames, filenames in os.walk(root):
                dirnames[:] = [
                    d for d in dirnames
                    if d not in self.ignored_dirs and not d.startswith(".")
                    and not self._is_excluded(self._rel(os.path.join(dirpath, d), root))
                ]
                for fname in filenames:
                    fpath = os.path.join(dirpath, fname)
                    if self._is_excluded(self._rel(fpath, root)):
                        continue
                    self._analyze_one_file(fpath, root, result)

            self._scan_dependencies(root, result)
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
            return os.path.relpath(path, root)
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

        code_lines = count_code_lines(source)
        result.files.append(FileStat(path=rel, language=language, code_lines=code_lines, bytes=size))
        self._run_text_detectors(rel, source, language, result)

    # ------------------------------------------------------------------ #
    def _run_text_detectors(self, rel: str, source: str, language: Optional[str],
                            result: AnalysisResult) -> None:
        """Esegue i rilevatori testuali su un sorgente già in memoria."""
        start = len(result.violations)

        # Dockerfile: analisi dedicata.
        if language == "dockerfile":
            self._check_dockerfile(rel, source, result)

        # Regole regex (sul sorgente senza commenti).
        self._apply_regex_rules(rel, source, language, result)

        # Cicli annidati.
        self._check_nested_loops(rel, source, language, result)

        # Rilevatori AST per Python.
        if language == "python":
            self._apply_python_ast(rel, source, result)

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
        code_lines = count_code_lines(source)
        size = len(source.encode("utf-8", "replace"))
        result.files.append(FileStat(path=name, language=language,
                                      code_lines=code_lines, bytes=size))
        self._run_text_detectors(name, source, language, result)
        return result

    # ------------------------------------------------------------------ #
    def _apply_regex_rules(self, rel: str, source: str, language: Optional[str],
                           result: AnalysisResult) -> None:
        # I file di tipo sconosciuto (binari, docs senza estensione nota) non
        # vengono scanditi dalle regole regex per evitare falsi positivi.
        if language is None:
            return
        cleaned = strip_comments(source, language)
        cleaned_lines = cleaned.splitlines()
        original_lines = source.splitlines()

        for rule in self.rules:
            if rule.detector != "regex" or rule.id not in self._compiled:
                continue
            if rule.id not in self.enabled_ids:
                continue
            if rule.languages and language not in rule.languages:
                continue
            pattern = self._compiled[rule.id]
            absent = self._absent.get(rule.id)
            for idx, line in enumerate(cleaned_lines):
                m = pattern.search(line)
                if not m:
                    continue
                if absent and absent.search(line):
                    continue
                snippet = original_lines[idx].strip() if idx < len(original_lines) else line.strip()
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
    def _check_nested_loops(self, rel: str, source: str, language: Optional[str],
                            result: AnalysisResult) -> None:
        if "GC001" not in self.enabled_ids:
            return
        # Python è gestito dall'AST; qui solo i linguaggi C-like.
        if language not in C_LIKE:
            return
        masked = mask_code(source, language)
        original_lines = source.splitlines()
        for line_no in detect_nested_loops_clike(masked):
            snippet = original_lines[line_no - 1].strip() if 0 < line_no <= len(original_lines) else ""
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
    def _apply_python_ast(self, rel: str, source: str, result: AnalysisResult) -> None:
        try:
            tree = ast.parse(source)
        except SyntaxError as exc:
            result.errors.append(f"{rel}: errore di sintassi Python ({exc.msg})")
            return
        detector = _PythonAstDetector(rel, self.enabled_ids)
        detector.visit(tree)
        # Aggiunge lo snippet alle violazioni AST.
        lines = source.splitlines()
        for v in detector.violations:
            if 0 < v.line <= len(lines):
                v.snippet = lines[v.line - 1].strip()[:200]
        result.violations.extend(detector.violations)

    # ------------------------------------------------------------------ #
    def _check_dockerfile(self, rel: str, source: str, result: AnalysisResult) -> None:
        lines = source.splitlines()
        from_lines = []
        has_stage_alias = False
        heavy_names = {"node", "python", "golang", "go", "openjdk", "ruby",
                       "php", "debian", "ubuntu", "maven", "gradle", "rust"}
        for idx, raw in enumerate(lines):
            line = raw.strip()
            upper = line.upper()
            if upper.startswith("FROM "):
                from_lines.append((idx + 1, line))
                if _DOCKER_STAGE_RE.search(line):
                    has_stage_alias = True
                parts = line.split()
                image = parts[1] if len(parts) > 1 else ""
                base = image.split("/")[-1]
                name = base.split(":")[0].lower()
                tag = base.split(":")[1].lower() if ":" in base else ""
                # GC080: tag :latest oppure tag assente.
                if "GC080" in self.enabled_ids and (":latest" in image or ":" not in base):
                    self._dock_add(result, rel, idx + 1, line, "GC080",
                                   "Immagine base senza tag fissato (:latest).")
                # GC083: immagine base non-slim.
                if ("GC083" in self.enabled_ids and name in heavy_names
                        and "slim" not in tag and "alpine" not in tag):
                    self._dock_add(result, rel, idx + 1, line, "GC083",
                                   "Immagine base non-slim: preferisci una variante -slim/-alpine.")
            elif upper.startswith("RUN ") and "GC082" in self.enabled_ids:
                if _PIP_INSTALL_RE.search(line) and "--no-cache-dir" not in line:
                    self._dock_add(result, rel, idx + 1, line, "GC082",
                                   "pip install senza --no-cache-dir: cache inutile nell'immagine.")
                elif _APT_INSTALL_RE.search(line) and "--no-install-recommends" not in line:
                    self._dock_add(result, rel, idx + 1, line, "GC082",
                                   "apt install senza --no-install-recommends: pacchetti superflui.")
            elif upper.startswith("ADD ") and "GC084" in self.enabled_ids:
                if ("http" not in line.lower()
                        and not _ARCHIVE_EXT_RE.search(line)):
                    self._dock_add(result, rel, idx + 1, line, "GC084",
                                   "ADD per file locali: preferisci COPY.")
        # GC081: nessuna multi-stage build su base "pesante".
        if "GC081" in self.enabled_ids and from_lines and not has_stage_alias:
            heavy_base = re.compile(r"\b(node|python|golang|maven|gradle|openjdk|rust|ruby)\b", re.IGNORECASE)
            if any(heavy_base.search(l) for _, l in from_lines):
                line_no, line = from_lines[0]
                self._dock_add(result, rel, line_no, line, "GC081",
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
    def _scan_dependencies(self, root: str, result: AnalysisResult) -> None:
        if not ({"GC051", "GC052"} & self.enabled_ids):
            return
        # requirements*.txt
        for fname in os.listdir(root) if os.path.isdir(root) else []:
            low = fname.lower()
            fpath = os.path.join(root, fname)
            if not os.path.isfile(fpath):
                continue
            if low.startswith("requirements") and low.endswith(".txt"):
                self._scan_requirements(fpath, self._rel(fpath, root), result)
            elif low == "package.json":
                self._scan_package_json(fpath, self._rel(fpath, root), result)

    def _scan_requirements(self, fpath: str, rel: str, result: AnalysisResult) -> None:
        try:
            with open(fpath, "r", encoding="utf-8", errors="ignore") as fh:
                lines = fh.read().splitlines()  # greenindex: ignore GC010 (manifest di dipendenze, file piccolo)
        except OSError:
            return
        supp = parse_suppressions("\n".join(lines))
        for idx, line in enumerate(lines):
            name = _REQ_NAME_SPLIT_RE.split(line.strip(), maxsplit=1)[0].strip().lower()
            if "GC051" in self.enabled_ids and name in HEAVY_DEPENDENCIES \
                    and not supp.is_suppressed(idx + 1, "GC051"):
                result.violations.append(
                    Violation(
                        rule_id="GC051",
                        path=rel,
                        line=idx + 1,
                        snippet=line.strip()[:200],
                        message=f"Dipendenza pesante '{name}': {HEAVY_DEPENDENCIES[name]}.",
                    )
                )
            stripped = line.strip()
            if ("GC052" in self.enabled_ids and stripped and not stripped.startswith("#")
                    and not supp.is_suppressed(idx + 1, "GC052")):
                has_pin = _VERSION_PIN_RE.search(stripped)
                if name and not has_pin:
                    result.violations.append(
                        Violation(
                            rule_id="GC052",
                            path=rel,
                            line=idx + 1,
                            snippet=stripped[:200],
                            message=f"Dipendenza '{name}' senza vincolo di versione.",
                        )
                    )

    def _scan_package_json(self, fpath: str, rel: str, result: AnalysisResult) -> None:
        try:
            with open(fpath, "r", encoding="utf-8", errors="ignore") as fh:
                text = fh.read()  # greenindex: ignore GC010 (package.json, file piccolo)
        except OSError:
            return
        try:
            manifest = json.loads(text)
        except json.JSONDecodeError:
            return

        lines = text.splitlines()
        dependency_sections = (
            "dependencies",
            "devDependencies",
            "peerDependencies",
            "optionalDependencies",
        )
        for section in dependency_sections:
            deps = manifest.get(section)
            if not isinstance(deps, dict):
                continue
            for name, raw_version in deps.items():
                dep_name = str(name).lower()
                version = str(raw_version).strip().lower()
                line_no, snippet = _find_manifest_dependency_line(lines, name)
                if "GC051" in self.enabled_ids and dep_name in HEAVY_DEPENDENCIES:
                    result.violations.append(
                        Violation(
                            rule_id="GC051",
                            path=rel,
                            line=line_no,
                            snippet=snippet[:200],
                            message=f"Dipendenza pesante '{dep_name}': {HEAVY_DEPENDENCIES[dep_name]}.",
                        )
                    )
                if "GC052" in self.enabled_ids:
                    if version in {"*", "x", "latest"} or version.endswith(".x"):
                        result.violations.append(
                            Violation(
                                rule_id="GC052",
                                path=rel,
                                line=line_no,
                                snippet=snippet[:200],
                                message=f"Dipendenza '{dep_name}' con versione non vincolata ({version}).",
                            )
                        )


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
