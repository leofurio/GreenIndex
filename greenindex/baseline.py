"""Baseline delle violazioni: "non peggiorare" invece di "azzera tutto".

La baseline fotografa le violazioni esistenti in un file JSON; nelle analisi
successive quelle violazioni vengono ignorate dal punteggio e dal gate CI, che
quindi scatta solo sulle violazioni *nuove*. È il meccanismo che rende
adottabile il gate su un progetto con debito pregresso.

Ogni violazione è identificata da un fingerprint stabile calcolato su
(regola, percorso, contenuto della riga) — non sul numero di riga, così lo
spostamento del codice non invalida la baseline. Fingerprint identici (stessa
riga ripetuta nello stesso file) vengono contati.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from datetime import datetime
from typing import Dict, Iterable, List, Tuple

from .rules import Violation

BASELINE_VERSION = 1

_WS_RE = re.compile(r"\s+")


def fingerprint(violation: Violation) -> str:
    """Fingerprint stabile di una violazione (indipendente dal numero di riga)."""
    basis = _WS_RE.sub(" ", violation.snippet.strip()) or f"L{violation.line}"
    raw = f"{violation.rule_id}|{violation.path}|{basis}"
    return hashlib.sha1(raw.encode("utf-8", "replace")).hexdigest()[:16]


def build_baseline(violations: Iterable[Violation]) -> Dict[str, int]:
    counts: Dict[str, int] = {}
    for v in violations:
        fp = fingerprint(v)
        counts[fp] = counts.get(fp, 0) + 1
    return counts


def write_baseline(violations: Iterable[Violation], path: str) -> int:
    """Scrive la baseline su `path`. Restituisce il numero di violazioni fotografate."""
    violations = list(violations)
    payload = {
        "version": BASELINE_VERSION,
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "total": len(violations),
        "fingerprints": build_baseline(violations),
    }
    directory = os.path.dirname(os.path.abspath(path))
    if directory:
        os.makedirs(directory, exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, indent=2, ensure_ascii=False)
        fh.write("\n")
    return len(violations)


def load_baseline(path: str) -> Dict[str, int]:
    """Carica i fingerprint da un file baseline. Solleva ValueError se non valido."""
    with open(path, "r", encoding="utf-8") as fh:
        payload = json.load(fh)
    fingerprints = payload.get("fingerprints")
    if not isinstance(fingerprints, dict):
        raise ValueError(f"File baseline non valido: {path}")
    return {str(k): int(v) for k, v in fingerprints.items()}


def apply_baseline(violations: Iterable[Violation],
                   counts: Dict[str, int]) -> Tuple[List[Violation], int]:
    """Filtra le violazioni presenti in baseline.

    Restituisce (violazioni_nuove, numero_soppresse). Ogni fingerprint in
    baseline "assorbe" al massimo il numero di occorrenze fotografate.
    """
    remaining = dict(counts)
    kept: List[Violation] = []
    suppressed = 0
    for v in violations:
        fp = fingerprint(v)
        if remaining.get(fp, 0) > 0:
            remaining[fp] -= 1
            suppressed += 1
        else:
            kept.append(v)
    return kept, suppressed
