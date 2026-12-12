"""Řídicí vrstva AI Etsy Manageru nad výkonným jádrem EtsyBrowser.

Databáze eviduje metadata a cesty; produktové soubory zůstávají ve
stávajících složkách. Žádné tajemství se do databáze neukládá.
Návrh: docs/navrh-ridici-vrstvy.md
"""

from manager.db import DEFAULT_DB_PATH, connect, current_version, migrate

__all__ = ["DEFAULT_DB_PATH", "connect", "current_version", "migrate"]
