# Zálohy do cloudu (bod 76)

Kód sám nikam nic nenahrává a nepotřebuje účet majitele. Vytváří
ověřitelný balíček zálohy do exportní složky; synchronizaci do cloudu
dělá desktopový klient Google Drive (případně OneDrive) majitele.

## Vytvoření balíčku

```python
from manager import cloud_backup
bundle = cloud_backup.create_export_bundle(
    export_dir="data/cloud-export",
    extra_paths=["Singles", "Bundles"],   # produktový sklad, volitelné
)
print(cloud_backup.verify_export_bundle(bundle))
cloud_backup.prune_export_bundles("data/cloud-export", keep=8)
```

Balíček `etsybrowser-zaloha-<datum>.zip` obsahuje konzistentní zálohu
databáze (`manager.db`), přidané soubory skladu a `manifest.json` se
SHA-256 otisky. Tajemství se do balíčku nikdy nepřidávají: denylist
vzorů (`*token*`, `credentials*`, `*.p12`, `*.pem`, `*.key`, `id_rsa*`,
`.env*`, `config.json`) platí pro každý soubor v přidaných složkách,
takže např. `etsy_tokens.json` ani `credentials.json` se do exportu
nedostanou. Bez explicitní cesty se exportuje databáze z
`MANAGER_DB_PATH` (stejná jako v GUI přehledech a monitoringu).
Exportní složka `data/cloud-export/` je v `.gitignore`.

## Rytmus a synchronizace (majitel)

1. Jednou nastavit desktopového klienta Google Drive/OneDrive tak, aby
   synchronizoval složku `data/cloud-export/` (nebo export směřovat
   přímo do synchronizované složky).
2. Balíček vytvářet nejméně jednou týdně při provozu a po každé dávce
   vývoje; `cloud_backup.backup_due(posledni)` a stránka
   `/manager/monitoring` hlídají stáří zálohy.
3. V cloudu ponechat několik verzí; starší mazat až po ověření novější.

## Kontrola obnovy

1. Stáhnout balíček z cloudu na testovací místo.
2. `verify_export_bundle` musí vrátit `ok: True` (otisky + integrita DB).
3. Databázi z balíčku obnovit přes `manager.backup.restore_database`
   podle `docs/zalohovani-databaze.md` a zkontrolovat `/manager`.

Offline ověřeno testy `tests/test_manager_operations.py`: balíček vznikne,
otisky sedí, upravený balíček se pozná, tajemství se vynechají, obnova
databáze z balíčku je kryta testy bodu 28. Zbývá na majitele: nastavení
synchronizace složky v jeho Google Drive/OneDrive a první skutečná
kontrola stažení z cloudu.
