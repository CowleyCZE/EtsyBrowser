"""Bezpečné cesty a názvy souborů (bod 99).

Jediný helper „cesta uvnitř kořene“ pro vstupy ovlivnitelné z GUI/MCP
(archivace fronty, názvy variant a screenshotů): relativní cesta se
vyřeší vůči kořenu a výsledek musí zůstat uvnitř kořene, jinak se
odmítne — ``../`` ani absolutní cesta ven neprojde a soubor mimo
kořen se nedotkne.
"""

from __future__ import annotations

import re
import unicodedata
from pathlib import Path


def resolve_inside_root(root: str | Path, relative: str | Path) -> Path:
    """Vrátí ``root/relative`` ověřené uvnitř kořene, jinak ValueError.

    Odmítá prázdnou cestu, absolutní cestu, ``..`` únik i symlink
    mířící ven (resolve obou stran). Samotný kořen jako cíl odmítá
    také — volající pracuje se souborem uvnitř, ne s kořenem.
    """
    root_path = Path(root).resolve()
    raw = str(relative or "").strip()
    if not raw:
        raise ValueError("Cesta nesmí být prázdná.")
    candidate = Path(raw)
    if candidate.is_absolute():
        raise ValueError(f"Absolutní cesta není povolená: {raw}")
    resolved = (root_path / candidate).resolve()
    if resolved == root_path or root_path not in resolved.parents:
        raise ValueError(f"Cesta míří mimo povolený kořen {root_path}: {raw}")
    return resolved


def sanitize_filename_component(value, *, fallback: str = "soubor",
                                max_length: int = 80) -> str:
    """Bezpečná část názvu souboru z libovolného textu (purpose, titulek).

    Diakritika se složí na ASCII, vše kromě písmen/číslic/-/_ se
    nahradí podtržítkem; výsledek nikdy neobsahuje oddělovač cesty
    ani ``..``, takže z něj nejde uniknout z cílové složky.
    """
    text = unicodedata.normalize("NFKD", str(value or ""))
    text = text.encode("ascii", "ignore").decode("ascii")
    text = re.sub(r"[^A-Za-z0-9_-]+", "_", text).strip("._-")
    text = re.sub(r"_{2,}", "_", text)[:max_length].strip("._-")
    return text or fallback
