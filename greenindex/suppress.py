"""Soppressione inline delle violazioni (`greenindex: ignore`).

Un marcatore in un commento permette di silenziare una segnalazione puntuale
senza disattivare la regola per tutto il repository:

    time.sleep(backoff)        # greenindex: ignore GC003
    query = "SELECT * FROM t"  -- greenindex: ignore
    # greenindex: ignore GC020, GC021   (commento da solo: vale per la riga dopo)
    resp = requests.get(url)

Forme supportate (in qualunque sintassi di commento, il parser guarda il testo):

* ``greenindex: ignore``            -> ignora tutte le regole sulla riga;
* ``greenindex: ignore GC003``      -> ignora solo le regole elencate
  (separatori ammessi: spazi o virgole);
* ``greenindex: ignore-file``       -> ignora l'intero file.

Se il marcatore è su una riga di solo commento, la soppressione si applica
alla riga successiva (utile quando il commento in coda non è pratico).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Dict, Optional, Set

from .textutils import strip_comments

_MARKER_RE = re.compile(
    r"greenindex:\s*ignore(?P<file>-file)?(?P<rules>[\s:=,]*(?:GC\d+[\s,]*)*)",
    re.IGNORECASE,
)
_RULE_RE = re.compile(r"GC\d+", re.IGNORECASE)

# Prefissi di commento usati come euristica quando il linguaggio è ignoto.
_COMMENT_PREFIXES = ("#", "//", "--", ";", "*", "/*", "<!--", "%")


@dataclass
class Suppressions:
    """Soppressioni raccolte da un singolo file sorgente."""

    ignore_file: bool = False
    # riga -> set di regole soppresse; None = tutte le regole.
    lines: Dict[int, Optional[Set[str]]] = field(default_factory=dict)

    def is_suppressed(self, line: int, rule_id: str) -> bool:
        if self.ignore_file:
            return True
        if line not in self.lines:
            return False
        rules = self.lines[line]
        return rules is None or rule_id.upper() in rules

    def __bool__(self) -> bool:  # pragma: no cover - comodità
        return self.ignore_file or bool(self.lines)


def _add_line(supp: Suppressions, line_no: int, rules: Optional[Set[str]]) -> None:
    existing = supp.lines.get(line_no, set())
    if rules is None or existing is None:
        supp.lines[line_no] = None
    else:
        supp.lines[line_no] = existing | rules


def _is_comment_only(original_line: str, cleaned_line: Optional[str]) -> bool:
    """Vero se la riga contiene solo il commento (nessun codice)."""
    if cleaned_line is not None:
        return not cleaned_line.strip()
    stripped = original_line.lstrip()
    return stripped.startswith(_COMMENT_PREFIXES)


def parse_suppressions(source: str, language: Optional[str] = None) -> Suppressions:
    """Estrae i marcatori `greenindex: ignore` da un sorgente."""
    supp = Suppressions()
    if "greenindex" not in source:  # fast path: nessun marcatore
        return supp

    original_lines = source.splitlines()
    cleaned_lines: Optional[list] = None
    if language:
        cleaned_lines = strip_comments(source, language).splitlines()

    for idx, line in enumerate(original_lines):
        if "greenindex" not in line.lower():
            continue
        m = _MARKER_RE.search(line)
        if not m:
            continue
        if m.group("file"):
            supp.ignore_file = True
            return supp
        listed = {r.upper() for r in _RULE_RE.findall(m.group("rules") or "")}
        rules: Optional[Set[str]] = listed or None

        cleaned = None
        if cleaned_lines is not None and idx < len(cleaned_lines):
            cleaned = cleaned_lines[idx]
        target = idx + 2 if _is_comment_only(line, cleaned) else idx + 1
        _add_line(supp, target, rules)

    return supp
