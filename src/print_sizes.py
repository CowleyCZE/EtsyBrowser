"""Tiskové velikosti, výběr vyráběných sad a výpočet ztráty středového ořezu (S-7).

Lehký modul (jen stdlib) — používá ho automatizace i GUI (diagnostika, nastavení,
náhledy ořezů) bez nutnosti importovat Pillow.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Set, Tuple

CROP_WARNING_FRACTION = 0.30  # varování, když středový ořez ztratí víc než 30 % obrazu


def _size(label: str) -> Dict[str, Any]:
    dims = label.split("-")[1]
    w, h = dims.split("x")
    return {"name": label, "w": int(w), "h": int(h)}


PORTRAIT_SIZES = [_size(s) for s in ("15x20-4500x6000", "16x20-4800x6000", "12x18-4000x6000", "11x14-3300x4200", "12x12-3600x3600")]
LANDSCAPE_SIZES = [_size(s) for s in ("20x15-6000x4500", "20x16-6000x4800", "18x12-6000x4000", "14x11-4200x3300", "12x12-3600x3600")]
SQUARE_SIZES = [_size(s) for s in ("12x12-3600x3600", "16x16-4800x4800", "20x20-6000x6000")]


def base_print_sizes_for(size: Tuple[int, int]) -> List[Dict[str, Any]]:
    """Vrátí základní sadu tiskových velikostí podle poměru stran zdroje (šířka, výška)."""
    w, h = size
    aspect = w / h if h else 1.0
    if 0.9 <= aspect <= 1.1:
        return SQUARE_SIZES
    return LANDSCAPE_SIZES if aspect > 1 else PORTRAIT_SIZES


def print_sizes_for(size: Tuple[int, int], only: Optional[Set[str]] = None) -> List[Dict[str, Any]]:
    """Sada velikostí k vyrobení; `only` = tokeny vyráběných velikostí (S-7, config print_sizes).

    Nevybírá-li se nic (nebo nic vhodného pro danou orientaci), vrací celou základní sadu,
    aby generování nikdy nezůstalo bez tisků.
    """
    group = base_print_sizes_for(size)
    if not only:
        return group
    filtered = [s for s in group if s["name"].split("-")[0] in only]
    return filtered or group


def size_token(size_def: Dict[str, Any]) -> str:
    return size_def["name"].split("-")[0]


def crop_loss_fraction(img_size: Tuple[int, int], target_w: int, target_h: int) -> float:
    """Podíl plochy obrazu ztracený středovým ořezem na poměr cílové tiskové velikosti (0.0–1.0)."""
    w, h = img_size
    if not w or not h or not target_w or not target_h:
        return 0.0
    src_aspect = w / h
    target_aspect = target_w / target_h
    if abs(src_aspect - target_aspect) < 0.01:
        return 0.0
    if src_aspect > target_aspect:  # ořez po šířce
        return 1.0 - (h * target_aspect) / w
    return 1.0 - (w / target_aspect) / h


def crop_warnings_for(img_size: Tuple[int, int], fraction: float = CROP_WARNING_FRACTION) -> List[str]:
    """Varování pro tiskové velikosti, kde by středový ořez ztratil více než `fraction` obrazu."""
    warnings = []
    for size_def in base_print_sizes_for(img_size):
        loss = crop_loss_fraction(img_size, size_def["w"], size_def["h"])
        if loss > fraction:
            warnings.append(f"{size_def['name']}: ořez ztratí ~{round(loss * 100)} % obrazu.")
    return warnings


def catalogue() -> List[Dict[str, str]]:
    """Všechny známé velikosti pro GUI (unikátní tokeny s orientací), v ustáleném pořadí."""
    out: List[Dict[str, str]] = []
    seen: Set[str] = set()
    for label, group in (("Portrét", PORTRAIT_SIZES), ("Krajina", LANDSCAPE_SIZES), ("Čtverec", SQUARE_SIZES)):
        for size_def in group:
            token = size_token(size_def)
            if token not in seen:
                seen.add(token)
                out.append({"token": token, "group": label})
    return out
