"""Generazione del badge SVG con punteggio e classe GreenIndex.

Produce un badge "flat" autonomo (nessuna dipendenza, nessuna richiesta
esterna) da committare nel repository o pubblicare come artefatto CI:

    greenindex analyze . --badge greenindex.svg

e nel README:

    ![GreenIndex](greenindex.svg)
"""

from __future__ import annotations

from xml.sax.saxutils import escape

from .scoring import GreenIndexResult

# Larghezza approssimata di un carattere del font del badge (Verdana 11px).
_CHAR_W = 6.7
_PAD = 10
_HEIGHT = 20


def render_badge(index: GreenIndexResult, label: str = "GreenIndex") -> str:
    """Restituisce l'SVG del badge per un risultato GreenIndex."""
    value = f"{index.score:g} · {index.grade}"
    return _flat_badge(label, value, index.grade_color)


def _flat_badge(label: str, value: str, color: str) -> str:
    label_w = round(len(label) * _CHAR_W + _PAD)
    value_w = round(len(value) * _CHAR_W + _PAD)
    total_w = label_w + value_w
    label_x = label_w / 2
    value_x = label_w + value_w / 2
    label_e, value_e = escape(label), escape(value)

    return f"""<svg xmlns="http://www.w3.org/2000/svg" width="{total_w}" height="{_HEIGHT}" role="img" aria-label="{label_e}: {value_e}">
  <title>{label_e}: {value_e}</title>
  <linearGradient id="s" x2="0" y2="100%">
    <stop offset="0" stop-color="#bbb" stop-opacity=".1"/>
    <stop offset="1" stop-opacity=".1"/>
  </linearGradient>
  <clipPath id="r"><rect width="{total_w}" height="{_HEIGHT}" rx="3" fill="#fff"/></clipPath>
  <g clip-path="url(#r)">
    <rect width="{label_w}" height="{_HEIGHT}" fill="#555"/>
    <rect x="{label_w}" width="{value_w}" height="{_HEIGHT}" fill="{color}"/>
    <rect width="{total_w}" height="{_HEIGHT}" fill="url(#s)"/>
  </g>
  <g fill="#fff" text-anchor="middle" font-family="Verdana,Geneva,DejaVu Sans,sans-serif" font-size="11">
    <text x="{label_x}" y="15" fill="#010101" fill-opacity=".3">{label_e}</text>
    <text x="{label_x}" y="14">{label_e}</text>
    <text x="{value_x}" y="15" fill="#010101" fill-opacity=".3">{value_e}</text>
    <text x="{value_x}" y="14">{value_e}</text>
  </g>
</svg>
"""
