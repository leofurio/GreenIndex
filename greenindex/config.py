"""Configurazione per-repository di GreenIndex.

La configurazione vive nel repository analizzato, in `.greenindex.toml`:

    [greenindex]
    disable   = ["GC041", "GC051"]      # regole da disattivare
    exclude   = ["migrations/*", "legacy/**"]  # path da escludere (fnmatch)
    k         = 1.0                      # costante di scala del punteggio
    min_score = 70                       # soglia per il gate CI
    baseline  = ".greenindex-baseline.json"
    include_tests = false                # true = anche i test pesano sul punteggio

In alternativa la stessa tabella può stare in `pyproject.toml` sotto
`[tool.greenindex]`. Le opzioni passate da riga di comando hanno sempre la
precedenza sulla configurazione.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import List, Optional, Set

try:  # Python >= 3.11
    import tomllib as _toml
except ImportError:  # pragma: no cover - Python 3.8-3.10
    try:
        import tomli as _toml  # type: ignore[no-redef]
    except ImportError:
        _toml = None  # type: ignore[assignment]

CONFIG_FILENAME = ".greenindex.toml"
DEFAULT_BASELINE_FILENAME = ".greenindex-baseline.json"


@dataclass
class Config:
    """Configurazione effettiva per un'analisi."""

    disable: Set[str] = field(default_factory=set)
    exclude: List[str] = field(default_factory=list)
    k: Optional[float] = None
    min_score: Optional[float] = None
    baseline: Optional[str] = None
    include_tests: bool = False
    # Percorso del file da cui è stata letta (None = nessuna config trovata).
    source: Optional[str] = None
    errors: List[str] = field(default_factory=list)


def parse_toml(text: str) -> Optional[dict]:
    """Interpreta un testo TOML; None se non valido o senza parser disponibile."""
    if _toml is None:  # pragma: no cover
        return None
    try:
        return _toml.loads(text)
    except ValueError:
        return None


def load_config(root: str) -> Config:
    """Legge la configurazione dal repository `root` (se presente)."""
    if not os.path.isdir(root):
        root = os.path.dirname(root) or "."

    candidate = os.path.join(root, CONFIG_FILENAME)
    if os.path.isfile(candidate):
        return _read_toml(candidate, table_path=("greenindex",))

    pyproject = os.path.join(root, "pyproject.toml")
    if os.path.isfile(pyproject):
        cfg = _read_toml(pyproject, table_path=("tool", "greenindex"))
        # pyproject senza [tool.greenindex] = nessuna configurazione.
        if cfg.source and not _has_content(cfg):
            cfg.source = None
        return cfg

    return Config()


def _has_content(cfg: Config) -> bool:
    return bool(cfg.disable or cfg.exclude or cfg.errors
                or cfg.k is not None or cfg.min_score is not None
                or cfg.baseline is not None or cfg.include_tests)


def _read_toml(path: str, table_path) -> Config:
    cfg = Config()
    if _toml is None:  # pragma: no cover
        cfg.errors.append(
            f"{os.path.basename(path)} trovato ma nessun parser TOML disponibile "
            "(installa 'tomli' su Python < 3.11)."
        )
        return cfg
    try:
        with open(path, "rb") as fh:
            data = _toml.load(fh)
    except (OSError, ValueError) as exc:  # TOMLDecodeError deriva da ValueError
        cfg.errors.append(f"Configurazione non valida in {os.path.basename(path)}: {exc}")
        return cfg

    table = data
    for key in table_path:
        table = table.get(key, {}) if isinstance(table, dict) else {}
    if not isinstance(table, dict):
        table = {}

    cfg.source = path

    raw_disable = table.get("disable", [])
    if isinstance(raw_disable, list):
        cfg.disable = {str(r).strip().upper() for r in raw_disable if str(r).strip()}
    raw_exclude = table.get("exclude", [])
    if isinstance(raw_exclude, list):
        cfg.exclude = [str(p).strip() for p in raw_exclude if str(p).strip()]

    for key in ("k", "min_score"):
        value = table.get(key)
        if value is not None:
            try:
                setattr(cfg, key, float(value))
            except (TypeError, ValueError):
                cfg.errors.append(f"Valore non numerico per '{key}' nella configurazione.")

    cfg.include_tests = table.get("include_tests") is True

    baseline = table.get("baseline")
    if baseline is not None:
        cfg.baseline = str(baseline)

    return cfg
