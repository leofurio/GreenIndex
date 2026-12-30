"""Utility di testo: rilevamento del linguaggio e pulizia del sorgente.

Per ridurre i falsi positivi gli analizzatori non lavorano sul sorgente
grezzo ma su versioni "ripulite":

* :func:`strip_comments` rimuove i commenti mantenendo le stringhe (utile per
  le regole che cercano pattern anche dentro le stringhe, es. SQL);
* :func:`mask_code` rimuove sia commenti sia stringhe (utile per l'analisi
  strutturale, es. cicli annidati).

Entrambe preservano il numero di righe (i caratteri rimossi sono sostituiti
con spazi), così le segnalazioni mantengono i numeri di riga corretti.
"""

from __future__ import annotations

import os
import re
from typing import Dict, List, Optional, Tuple

# Estensione -> linguaggio canonico.
EXT_LANGUAGE: Dict[str, str] = {
    ".py": "python",
    ".pyw": "python",
    ".js": "javascript",
    ".jsx": "javascript",
    ".mjs": "javascript",
    ".cjs": "javascript",
    ".ts": "typescript",
    ".tsx": "typescript",
    ".java": "java",
    ".c": "c",
    ".h": "c",
    ".cpp": "cpp",
    ".cc": "cpp",
    ".cxx": "cpp",
    ".hpp": "cpp",
    ".cs": "csharp",
    ".go": "go",
    ".rb": "ruby",
    ".php": "php",
    ".rs": "rust",
    ".kt": "kotlin",
    ".swift": "swift",
    ".scala": "scala",
    ".sql": "sql",
    ".html": "html",
    ".htm": "html",
    ".vue": "html",
    ".css": "css",
    ".scss": "css",
    ".sass": "css",
    ".less": "css",
    ".yml": "yaml",
    ".yaml": "yaml",
    ".json": "json",
    ".toml": "toml",
    ".ini": "ini",
    ".cfg": "ini",
    ".env": "ini",
}

# Linguaggi con sintassi "C-like" (commenti // e /* */, blocchi con graffe).
C_LIKE = {
    "javascript",
    "typescript",
    "java",
    "c",
    "cpp",
    "csharp",
    "go",
    "rust",
    "kotlin",
    "swift",
    "scala",
    "php",
}

# Linguaggi per cui ha senso contare le righe come "codice".
CODE_LANGUAGES = C_LIKE | {"python", "ruby", "sql", "css", "html", "dockerfile"}


def detect_language(path: str) -> Optional[str]:
    """Determina il linguaggio dal nome/estensione del file."""
    name = os.path.basename(path)
    lower = name.lower()
    if lower == "dockerfile" or lower.endswith(".dockerfile") or lower.startswith("dockerfile."):
        return "dockerfile"
    _, ext = os.path.splitext(name)
    return EXT_LANGUAGE.get(ext.lower())


# --------------------------------------------------------------------------- #
# Tokenizer minimale: riconosce solo commenti e stringhe.
#
# Ogni linguaggio ha un'unica regex con i gruppi `c` (commento) e `s` (stringa).
# Scorrere il file con una regex compilata, invece che carattere per carattere,
# riduce di molto la CPU usata dall'analisi.
# --------------------------------------------------------------------------- #
_BLOCK = r"/\*.*?(?:\*/|\Z)"
_TRIPLE_D = r'"""[^"\\]*(?:(?:\\.|"(?!""))[^"\\]*)*(?:"""|\Z)'
_TRIPLE_S = r"'''[^'\\]*(?:(?:\\.|'(?!''))[^'\\]*)*(?:'''|\Z)"
# Una stringa normale non attraversa i newline (salvo escape).
_DQ = r'"(?:\\.|[^"\\\n])*"?'
_SQ = r"'(?:\\.|[^'\\\n])*'?"
_BACKTICK_LINE = r"`(?:\\.|[^`\\\n])*`?"
# Regex literal JS: solo dove può iniziare un'espressione, non dopo un operando.
_JS_REGEX = (r"(?<=[(,=:\[!&|?;{}])[ \t]*/(?![*/])"
             r"(?:\\[^\n]|\[(?:\\[^\n]|[^\]\\\n])*\]|[^/\\\[\n])+/")

_CommentsAndStrings = Tuple[Tuple[str, ...], Tuple[str, ...]]
_C_COMMENTS = (r"//[^\n]*", _BLOCK)
_JS: _CommentsAndStrings = (
    _C_COMMENTS, (_JS_REGEX, r"`(?:\\.|[^`\\])*(?:`|\Z)", _DQ, _SQ))
_C: _CommentsAndStrings = (_C_COMMENTS, (_DQ, r"(?<!\d)" + _SQ))  # 1'000 non è una stringa
_TRIPLE_QUOTED_C: _CommentsAndStrings = (_C_COMMENTS, (_TRIPLE_D, _DQ, _SQ))

_LEXICON: Dict[Optional[str], _CommentsAndStrings] = {
    "javascript": _JS,
    "typescript": _JS,
    "c": _C,
    "cpp": _C,
    "java": _TRIPLE_QUOTED_C,
    "kotlin": _TRIPLE_QUOTED_C,
    "scala": _TRIPLE_QUOTED_C,
    "swift": _TRIPLE_QUOTED_C,
    "csharp": (_C_COMMENTS, (r'@"(?:""|[^"])*(?:"|\Z)', _TRIPLE_D, _DQ, _SQ)),
    "go": (_C_COMMENTS, (r"`[^`]*(?:`|\Z)", _DQ, _SQ)),
    # In Rust l'apostrofo introduce anche i lifetime ('a), che non sono stringhe.
    "rust": (_C_COMMENTS, (r'\br(?P<h>\#*)".*?"(?P=h)', r'"(?:\\.|[^"\\])*"?',
                           r"'(?:\\[^\n]{1,9}?|[^'\\\n])'")),
    "php": (_C_COMMENTS + (r"\#(?!\[)[^\n]*",), (_DQ, _SQ, _BACKTICK_LINE)),
    "python": ((r"\#[^\n]*",), (_TRIPLE_D, _TRIPLE_S, _DQ, _SQ)),
    "ruby": ((r"^=begin\b.*?(?:^=end\b[^\n]*|\Z)", r"\#[^\n]*"), (_DQ, _SQ, _BACKTICK_LINE)),
    "sql": ((r"--[^\n]*", _BLOCK), (_DQ, _SQ)),
    # `//` è un commento solo in SCSS/Less; lo spazio prima esclude gli URL.
    "css": ((_BLOCK, r"(?:^|(?<=\s))//[^\n]*"), (_DQ, _SQ)),
    "html": ((r"<!--.*?(?:-->|\Z)",), ()),
    "yaml": ((r"(?:^|(?<=\s))\#[^\n]*",), (r"(?<!\w)" + _DQ, r"(?<!\w)" + _SQ)),
    "toml": ((r"\#[^\n]*",), (_TRIPLE_D, _TRIPLE_S, _DQ, _SQ)),
    "ini": ((r"^[ \t]*[;\#][^\n]*",), ()),
    "json": ((), (_DQ,)),
    "dockerfile": ((r"^[ \t]*\#[^\n]*",), (_DQ, _SQ)),
    None: ((r"\#[^\n]*",), (_DQ, _SQ)),
}


def _build_lexer(spec: _CommentsAndStrings) -> "re.Pattern[str]":
    comments, strings = spec
    groups = []
    if comments:
        groups.append("(?P<c>" + "|".join(comments) + ")")
    if strings:
        groups.append("(?P<s>" + "|".join(strings) + ")")
    return re.compile("|".join(groups), re.DOTALL | re.MULTILINE)


_LEXERS = {lang: _build_lexer(spec) for lang, spec in _LEXICON.items()}

# Tutto ciò che non è un separatore di riga per str.splitlines().
_NOT_EOL_RE = re.compile(r"[^\r\n\x0b\x0c\x1c-\x1e\x85\u2028\u2029]")


def _blank(text: str) -> str:
    """Sostituisce il testo con spazi, preservando le righe."""
    return _NOT_EOL_RE.sub(" ", text)


def _scrub(source: str, language: Optional[str], keep_strings: bool) -> str:
    """Sostituisce commenti (ed eventualmente stringhe) con spazi."""
    lexer = _LEXERS.get(language, _LEXERS[None])

    def replace(m: "re.Match[str]") -> str:
        if keep_strings and m.lastgroup != "c":
            return m.group()
        return _blank(m.group())

    return lexer.sub(replace, source)


def strip_comments(source: str, language: Optional[str]) -> str:
    """Rimuove i commenti mantenendo le stringhe."""
    return _scrub(source, language, keep_strings=True)


def mask_code(source: str, language: Optional[str]) -> str:
    """Rimuove commenti e contenuto delle stringhe (analisi strutturale)."""
    return _scrub(source, language, keep_strings=False)


def string_spans(source: str, language: Optional[str]) -> List[Tuple[int, int]]:
    """Intervalli (inizio, fine) delle stringhe letterali, in ordine."""
    lexer = _LEXERS.get(language, _LEXERS[None])
    return [m.span() for m in lexer.finditer(source) if m.lastgroup != "c"]


def count_code_lines(source: str) -> int:
    """Conta le righe non vuote (approssimazione delle righe di codice)."""
    return sum(1 for line in source.splitlines() if line.strip())
