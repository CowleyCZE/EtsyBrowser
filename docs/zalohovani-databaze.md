# Zálohování a obnova databáze řídicí vrstvy (bod 28)

Databáze řídicí vrstvy je jeden SQLite soubor (výchozí `data/manager.db`).
Produktové soubory zůstávají v lokálním skladu; zálohuje se obojí.

## Kdy záloha vzniká

- Automaticky před každou migrací schématu na existující databázi
  (`manager.db.migrate`, záloha do `data/backups/`).
- Automaticky před obnovou ze zálohy (bezpečnostní záloha aktuální databáze).
- Ručně kdykoli přes `manager.backup.backup_database()`.

## Záloha do cloudu (bod 9)

Lokální zálohy v `data/backups/` a produktový sklad se pravidelně kopírují
do cloudu (Google Drive, případně OneDrive). Doporučený rytmus: po každé
dávce vývoje a nejméně jednou týdně při provozu. Zálohy v cloudu se
nemažou automaticky; starší verze se odstraňují ručně po ověření novější.

## Obnova

1. Zastavit GUI, aby s databází nikdo nepracoval.
2. Vybrat zálohu (lokální `data/backups/` nebo staženou z cloudu).
3. Obnovit přes `manager.backup.restore_database(cesta_k_zaloze)` —
   funkce ověří integritu zálohy, aktuální databázi předem zálohuje
   a po obnově znovu ověří integritu i verzi schématu.
4. Spustit GUI a zkontrolovat přehled `/manager` (počty produktů).

Obnova je ověřena offline testem na kopii databáze
(`tests/test_manager_backup.py`): záloha obsahuje data, obnova vrátí
původní stav a bezpečnostní záloha zachová stav před obnovou.

## Co se nezálohuje do gitu

Databáze, její zálohy ani tajemství (`.env`, tokeny) do repozitáře
nepatří; kryje je `.gitignore`. Do gitu patří jen kód a dokumentace.
