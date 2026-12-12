"""Sdílené textové pomocné funkce řídicí vrstvy."""

from __future__ import annotations


def clean_text(value) -> str:
    """Hodnota jako oříznutý text; None/prázdné = prázdný řetězec."""
    return str(value or "").strip()
