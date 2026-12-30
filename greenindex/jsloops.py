"""Chiamate di rete e query ripetute dentro i cicli, per JavaScript/TypeScript.

Senza un parser JS (sarebbe una dipendenza pesante) si lavora sul sorgente
"mascherato", privo di commenti e stringhe, individuando due tipi di regione:

* **ripetute**: corpi di for/while/do e callback di forEach, map, filter, ...;
* **differite**: funzioni definite lì ma eseguite altrove (event handler,
  funzioni assegnate a una variabile o a una proprietà).

Una chiamata è "in un ciclo" se la regione più interna che la contiene è di
tipo ripetuto. L'iterabile (`for (const x of await fetch(u))`) resta fuori dal
corpo, perché è valutato una volta sola.
"""

from __future__ import annotations

import re
from typing import Dict, List, Tuple

# (GC020) client HTTP. Il prefisso esclude metodi omonimi (`repo.fetch()`).
_NETWORK_RE = re.compile(
    r"(?:(?<![\w$.])|(?<=\bwindow\.)|(?<=\bglobalThis\.)|(?<=\bself\.))"
    r"(?:fetch|axios|got|ky|superagent|\$http)"
    r"(?:\.(?:get|post|put|patch|delete|head|request))?\s*(?:<[^<>()]*>)?\("
    r"|(?<![\w$.])(?:\$|jQuery)\.(?:ajax|get|post|getJSON)\s*\("
    r"|(?<![\w$.])https?\.(?:get|request)\s*\("
    r"|\bnew\s+XMLHttpRequest\b"
)
# (GC021) driver SQL, Prisma, Mongoose, Sequelize, TypeORM.
_QUERY_RE = re.compile(
    r"\b(?:db|pool|conn|connection|knex|sequelize|pgClient|dbClient|trx|tx"
    r"|queryRunner|entityManager)\.(?:query|execute|raw)\s*(?:<[^()]*?>)?\("
    r"|\.\$(?:query|execute)Raw(?:Unsafe)?\b"
    r"|\b(?:prisma|trx|tx)\.\w+\.(?:find\w+|create|update|upsert|delete|count|aggregate|groupBy)\s*\("
    r"|\.(?:findOne|findById|findByPk|findUnique|findUniqueOrThrow|findFirst"
    r"|findFirstOrThrow|findMany|findOneBy|findOneOrFail|findAndCountAll|findByIdAndUpdate"
    r"|findByIdAndDelete|findOneAndUpdate|findOneAndDelete|insertOne|updateOne|deleteOne)"
    r"\s*(?:<[^()]*?>)?\("
    r"|\b[A-Z]\w*\.findAll\s*\("
)

_LOOP_RE = re.compile(r"(?<![\w$.])(for|while)\b\s*(?:await\s*)?\(|(?<![\w$.])do\s*\{")
# Un nuovo tentativo dopo un errore non è lavoro ripetuto per elemento.
_RETRY_RE = re.compile(r"attempt|retr(?:y|ies)|tries", re.IGNORECASE)
_CALLBACK_RE = re.compile(
    r"\.\s*(?:forEach|map|flatMap|filter|some|every|find|findIndex|reduce|reduceRight)"
    r"\s*(?:<[^()]*?>)?\(")
_ARROW = r"(?:async\s*)?(?:[\w$]+\s*=>|(?:<[^()]*?>\s*)?\()"
_FUNCTION_START_RE = re.compile(r"\s*(?:async\s+)?function\b|\s*" + _ARROW)
# `x = () =>`, `{ chiave: () => }`, `onClick={() => }`, `x = function`.
_ASSIGNED_RE = re.compile(r"(?<![=!<>])[=:]\s*\{?\s*(?=(?:async\s+)?function\b|" + _ARROW + ")")
_DECLARED_RE = re.compile(r"\bfunction\b\s*\*?\s*[\w$]+\s*(?:<[^()]*?>)?\(")
_LISTENER_RE = re.compile(r"\.\s*(?:on|once|addEventListener|addListener)\s*\(")
_AFTER_PARAMS_RE = re.compile(r"\s*(?::[^={};]+)?=>\s*")
_IDENT_ARROW_RE = re.compile(r"(?:async\s+)?[\w$]+\s*=>\s*")
_BRACKET_RE = re.compile(r"[()\[\]{}]")
_STOP_RE = re.compile(r"[()\[\]{};,]")
_BULK_RE = re.compile(r"\bbulk\w*\.", re.IGNORECASE)
_CALL_NAME_RE = re.compile(r"XMLHttpRequest|[\w$][\w$.]*")
_NOT_SPACE_RE = re.compile(r"\S")

_PAIRS = {")": "(", "]": "[", "}": "{"}


def _match_brackets(code: str) -> Dict[int, int]:
    """Posizione di chiusura per ogni parentesi aperta."""
    closing: Dict[int, int] = {}
    stack: List[Tuple[str, int]] = []
    for m in _BRACKET_RE.finditer(code):
        ch = m.group()
        if ch not in _PAIRS:
            stack.append((ch, m.start()))
        elif stack and stack[-1][0] == _PAIRS[ch]:
            closing[stack.pop()[1]] = m.start()
    return closing


class _Regions:
    def __init__(self, code: str):
        self.code = code
        self.closing = _match_brackets(code)
        # (inizio, fine, ripetuta)
        self.items: List[Tuple[int, int, bool]] = []
        self._collect_loops()
        self._collect_callbacks()
        self._collect_deferred()
        self.items.sort()

    def repeats(self, pos: int) -> bool:
        """Vero se la regione più interna che contiene `pos` è un ciclo."""
        innermost = False
        for start, end, repeated in self.items:
            if start > pos:
                break
            if pos < end:
                innermost = repeated
        return innermost

    def _body_end(self, start: int, stop_at_comma: bool) -> int:
        """Fine di un corpo: blocco `{}` oppure singola istruzione/espressione."""
        first = _NOT_SPACE_RE.search(self.code, start)
        if first is None:
            return start
        if first.group() == "{":
            return self.closing.get(first.start(), start)
        pos = first.start()
        while True:
            m = _STOP_RE.search(self.code, pos)
            if m is None:
                return len(self.code)
            ch = m.group()
            if ch in "([{":
                if m.start() not in self.closing:
                    return start
                pos = self.closing[m.start()] + 1
            elif ch == "," and not stop_at_comma:
                pos = m.end()
            else:
                return m.start()

    def _collect_loops(self) -> None:
        for m in _LOOP_RE.finditer(self.code):
            opening = m.end() - 1
            close = self.closing.get(opening)
            if close is None:
                continue
            if m.group(1) is None:  # do { ... }
                self.items.append((opening, close, True))
                continue
            retry = _RETRY_RE.search(self.code, opening, close)
            # La condizione di un while è rivalutata a ogni giro.
            start = opening if m.group(1) == "while" else close + 1
            self.items.append((start, self._body_end(close + 1, False), not retry))

    def _collect_callbacks(self) -> None:
        for m in _CALLBACK_RE.finditer(self.code):
            opening = m.end() - 1
            close = self.closing.get(opening)
            if close is not None and _FUNCTION_START_RE.match(self.code, m.end()):
                self.items.append((opening, close, True))

    def _collect_deferred(self) -> None:
        for m in _LISTENER_RE.finditer(self.code):
            close = self.closing.get(m.end() - 1)
            if close is not None:
                self.items.append((m.end() - 1, close, False))
        for m in _DECLARED_RE.finditer(self.code):
            self._add_function(m.start(), m.end() - 1, arrow=False)
        for m in _ASSIGNED_RE.finditer(self.code):
            ident = _IDENT_ARROW_RE.match(self.code, m.end())
            if ident:
                self.items.append((m.end(), self._body_end(ident.end(), True), False))
                continue
            params = self.code.find("(", m.end())
            arrow = "function" not in self.code[m.end():params]
            self._add_function(m.end(), params, arrow)

    def _add_function(self, start: int, params: int, arrow: bool) -> None:
        close = self.closing.get(params)
        if close is None:
            return
        body = close + 1
        if arrow:
            m = _AFTER_PARAMS_RE.match(self.code, body)
            if m is None:
                return  # era un'espressione tra parentesi, non una funzione
            body = m.end()
        else:
            body = self.code.find("{", body)
            if body < 0:
                return
        self.items.append((start, self._body_end(body, True), False))


def find_repeated_calls(masked: str) -> List[Tuple[str, int, str]]:
    """Restituisce (regola, posizione, chiamata) per ogni chiamata in un ciclo."""
    calls = [(m.start(), rule_id, m)
             for rule_id, pattern in (("GC020", _NETWORK_RE), ("GC021", _QUERY_RE))
             for m in pattern.finditer(masked)]
    if not calls:
        return []
    calls.sort(key=lambda call: call[0])
    regions = _Regions(masked)
    found: List[Tuple[str, int, str]] = []
    previous_end = -1
    for start, rule_id, m in calls:
        # `db.query(x).findOne(y)` è una sola query, non due.
        chained = previous_end >= 0 and not masked[previous_end + 1:start].strip()
        previous_end = regions.closing.get(m.end() - 1, -1)
        line_start = masked.rfind("\n", 0, start) + 1
        # `bulk.find(...).updateOne(...)` accoda in un batch: è già il rimedio.
        if chained or _BULK_RE.search(masked, line_start, start) or not regions.repeats(start):
            continue
        name = _CALL_NAME_RE.search(m.group())
        found.append((rule_id, start, name.group() if name else ""))
    return found
