# Šifrované zálohy na Google Drive (body 19 a 76)

EtsyBrowser umí jednou týdně vytvořit šifrovaný balíček s databází,
skladem a provozními daty, nahrát ho přes rclone na Google Drive,
ověřit vzdálenou velikost i SHA-256 a teprve potom smazat starší
verze podle retence.

Výchozí cíl je soukromá složka `Projekty/EtsyBrowser/Zálohy`.
Zálohy se nikdy nesdílejí odkazem „kdokoli s odkazem“. Delivery ZIPy
pro Etsy jsou jiná věc a do záložní složky nepatří.

## Co balíček obsahuje

- konzistentní kopii databáze řídicí vrstvy (`manager.db`),
- celý sklad produktů (`automation/02_Warehouse`) včetně licenční
  evidence a provenance souborů v produktových složkách,
- archiv, vstupní frontu a šablony mockupů, pokud existují,
- výzkumy, `prompts.json`, registry SKU/mockupů, `products.csv`
  a selektory,
- sanitizovanou konfiguraci (`config.sanitized.json`) jen se známými
  netajnými volbami,
- `manifest.json` se SHA-256 každého souboru,
- veřejný klíč zálohy a informace o zdrojích/commitu.

Do balíčku se nikdy nedostanou `.env`, Etsy tokeny, MCP klíče,
rclone OAuth token, soukromý klíč zálohy ani celý `config.json`.
Symlinky a soubory odpovídající denylistu tajemství se vynechají a
zapíšou do manifestu jako `skipped`.

## Šifrování a klíče

Automatická záloha používá asymetrické šifrování
X25519 + HKDF-SHA256 + AES-256-GCM:

- na notebooku je jen veřejný klíč
  `data/cloud-backup-public-key.pem`,
- soukromý klíč má majitel mimo notebook, například ve správci hesel
  nebo na externím disku,
- týdenní timer proto umí zálohu zašifrovat, ale neumí ji dešifrovat,
- bez soukromého klíče zálohu z Google Drive nepůjde obnovit.

Soukromý klíč nikdy neposílej do chatu, GitHubu ani přes MCP.
Fingerprint veřejného klíče je bezpečné zobrazit a porovnat;
samotný soukromý klíč ne.

## Jednorázové nastavení pro úplného začátečníka

### 1. Nainstaluj rclone

Otevři terminál v kořeni repozitáře EtsyBrowser a spusť:

```bash
sudo apt update
sudo apt install -y rclone
rclone version
```

Poslední příkaz má vypsat verzi rclone. Heslo pro `sudo` se při
psaní nezobrazuje; to je normální.

### 2. Vytvoř vlastní Google OAuth Client ID

Sdílené Client ID rclone se během roku 2026 ruší, proto se nesmí
nechat prázdné. Pro osobní použití použij Google **Personal mode**:
funguje jen pro tvůj Google účet, nevyžaduje ověření aplikace a
refresh token neexpiruje po sedmi dnech jako v režimu Testing.

1. Otevři <https://console.cloud.google.com/auth/overview/personal>.
2. Přihlas se Google účtem, na jehož Google Drive mají zálohy ležet.
3. Pokud stránka nabídne výběr projektu, zvol **Create a new project**.
   Název může zůstat výchozí, případně použij `EtsyBrowser zálohy`.
4. Jako typ aplikace zvol **Desktop app**.
5. Zaškrtni souhlas s podmínkami a klikni na **Continue**.
6. V dialogu **OAuth client created** si bezpečně ulož **Client ID**
   a **Client secret**. Client secret po zavření dialogu nemusí být
   znovu celý viditelný. Nikam ho neposílej v chatu.
7. V Google Cloud Console zkontroluj, že je vybraný právě vytvořený
   projekt. Otevři **APIs & Services → Library**, vyhledej přesně
   **Google Drive API**, otevři výsledek a klikni na **Enable**.
   Pokud tlačítko říká **Manage**, API už je zapnuté.
8. Otevři **Google Auth Platform → Data Access**. Pokud tam je
   **Add or remove scopes**, přidej ručně jen tento scope:

   ```text
   https://www.googleapis.com/auth/drive.file
   ```

   Potvrď **Add to table**, **Update** a dole **Save**. Nepřidávej
   plný scope `drive`, pokud k tomu není zvláštní důvod.

Scope `drive.file` znamená, že rclone vidí a mění jen soubory a
složky, které sám vytvořil. Nevidí zbytek tvého Drive. Důsledek je,
že existující složku `Projekty/EtsyBrowser` vytvořenou jinou cestou
rclone neuvidí a při první záloze vytvoří vlastní hierarchii se
stejnými názvy `Projekty/EtsyBrowser/Zálohy`. V Drive webu tak mohou
existovat dvě složky `Projekty`; zálohy budou v té vytvořené rclone.
Není to chyba a záložní složka se tím nesdílí.

### 3. Nastav rclone remote

V terminálu spusť:

```bash
rclone config
```

Odpovídej přesně takto:

1. `n/s/q>` → napiš `n` a Enter.
2. `name>` → napiš `etsybrowser-drive` a Enter.
3. `Storage>` → napiš `drive` a Enter.
4. `client_id>` → vlož vlastní Client ID z kroku 2 a Enter.
5. `client_secret>` → vlož vlastní Client secret a Enter.
6. `scope>` → napiš `3` a Enter. Volba 3 je `drive.file`.
7. `service_account_file>` → nech prázdné, jen Enter.
8. `Edit advanced config? y/n>` → napiš `n` a Enter.
9. `Use web browser to automatically authenticate...? y/n>` →
   napiš `y` a Enter.
10. Otevře se prohlížeč. Přihlas se stejným Google účtem jako
    v kroku 2 a povol přístup. Na obrazovce má být přístup jen
    k souborům používaným touto aplikací, ne ke všem souborům Drive.
11. Po návratu do terminálu má rclone napsat `Got code`.
12. `Configure this as a Shared Drive (Team Drive)? y/n>` →
    napiš `n` a Enter.
13. `Keep this "etsybrowser-drive" remote? y/e/d>` →
    napiš `y` a Enter.
14. V hlavním menu rclone config napiš `q` a Enter.

Potom ověř jen název remote, bez vypisování tokenu:

```bash
rclone listremotes
chmod 600 ~/.config/rclone/rclone.conf
```

Ve výpisu má být `etsybrowser-drive:`. Příkaz
`rclone config show etsybrowser-drive:` nepoužívej do chatu ani
screenshotů, protože může ukázat Client secret a token.

### 4. Vygeneruj klíče a nainstaluj timer

Nejdřív náhled bez změn:

```bash
bash deploy/cloud-backup-setup.sh --dry-run
```

Potom skutečné nastavení:

```bash
bash deploy/cloud-backup-setup.sh
```

Skript zkontroluje Python a rclone, pokud chybí veřejný klíč,
vygeneruje pár klíčů, soukromý klíč zapíše do
`~/Downloads/etsybrowser-backup-private-key.pem` s právy `0600`,
nainstaluje systemd user službu a timer a timer zapne jen tehdy,
když je remote i veřejný klíč připravený.

Ihned po vygenerování:

1. Přesuň soukromý klíč mimo notebook do správce hesel nebo na
   externí disk.
2. Ověř, že kopie mimo notebook existuje a jde otevřít/zkopírovat.
3. Smaž lokální kopii z `~/Downloads`.
4. Poznamenej si fingerprint veřejného klíče z výstupu setupu nebo
   ze stavu zálohy.

Existující klíče setup nikdy nepřepíše. Když veřejný klíč chybí, ale
soubor soukromého klíče už existuje, setup se zastaví a nic nepřepíše.

### 5. Zkontroluj připravenost

```bash
.venv/bin/python -m manager.cloud_backup_sync status
.venv/bin/python -m manager.cloud_backup_sync preview
systemctl --user status etsybrowser-cloud-backup.timer
```

Ve stavu má být `ready: true`, `rclone_installed: true`,
`rclone_remote_configured: true`, `public_key_configured: true`
a žádné `blockers`. Přes Muse totéž ukáže MCP nástroj
`manager_cloud_backup_status`.

## První záloha

První zálohu spusť vědomě, nečekej na timer:

```bash
.venv/bin/python -m manager.cloud_backup_sync run
```

Nebo přes Muse: `manager_cloud_backup_run` nejdřív s
`dry_run=true`, zkontroluj zdroje/cíl/retenci a živý běh potvrď
vydaným `confirm_token`.

Úspěšný běh znamená, že se ZIP vytvořil a ověřil proti manifestu i
integritě databáze, zašifroval veřejným klíčem, rclone ho nahrál na
Google Drive, vzdálená velikost a SHA-256 sedí s lokálním balíčkem,
teprve potom proběhla retence a stav se zapsal do
`data/cloud-backup-state.json` pro monitoring.

Lokálně se ponechají poslední dva šifrované balíčky v
`data/cloud-export/`; nejsou náhradou cloud kopie.

## Test obnovy na kopii

Test obnovy stáhne nejnovější zálohu z Google Drive do dočasné
složky, dešifruje ji soukromým klíčem, ověří manifest, SHA-256 všech
souborů a integritu databáze. Živou databázi ani sklad nepřepisuje.

Soukromý klíč si pro test dočasně zpřístupni lokálně, například
z externího disku, a spusť:

```bash
.venv/bin/python -m manager.cloud_backup_sync restore-test \
  --private-key /cesta/k/etsybrowser-backup-private-key.pem
```

Po testu dočasnou lokální kopii soukromého klíče zase smaž.
Výsledek a datum testu se zapíšou do stavu; monitoring varuje, když
test chybí nebo je starší než 90 dní.

Konkrétní starší balíček lze otestovat volbou `--bundle
etsybrowser-zaloha-YYYYMMDD-HHMMSS.zip.enc`.

## Automatický režim a retence

Timer běží každou neděli v 03:30 s náhodným zpožděním až 30 minut.
`Persistent=true` znamená, že když byl notebook vypnutý, záloha se
spustí po dalším startu user služeb.

Retence na Google Drive ponechá 8 nejnovějších balíčků a navíc
nejnovější balíček z každého z posledních 6 měsíců. Starší smaže až
po ověření novější zálohy. Mazání je trvalé
(`--drive-use-trash=false`), aby staré šifrované balíčky dál
nezabíraly kvótu v koši.

Po publikaci produktu nebo větší dávce změn je vhodné spustit zálohu
i ručně, nečekat na neděli.

## Monitoring

Stránka `/manager/monitoring` a MCP `manager_monitoring` hlídají
poslední ověřenou zálohu na Google Drive, varování po 7 dnech bez
úspěšné zálohy, kritický stav po 30 dnech, novější selhaný pokus,
selhání retence a chybějící nebo více než 90 dní starý test obnovy.

Samotný lokální export bez záznamu o ověřeném nahrání monitoring
nepovažuje za cloud zálohu.

## Nastavení přes .env

Výchozí hodnoty lze změnit v `.env`; tajemství sem nepatří:

```dotenv
ETSYBROWSER_BACKUP_REMOTE=etsybrowser-drive
ETSYBROWSER_BACKUP_REMOTE_PATH=Projekty/EtsyBrowser/Zálohy
ETSYBROWSER_BACKUP_KEEP_WEEKLY=8
ETSYBROWSER_BACKUP_KEEP_MONTHLY=6
```

Další volitelné cesty jsou v `.env.example`. Po změně remote/cesty
nejdřív spusť `preview` a ověř, že nový cíl je soukromý a správný.

## Řešení potíží

- **`rclone není nainstalovaný`** — nainstaluj ho podle kroku 1.
- **Remote není nastavený** — zopakuj `rclone config`; název musí být
  přesně `etsybrowser-drive`, pokud není v `.env` jiný.
- **Google hlásí neplatný Client ID/Secret** — zkontroluj, že jsi
  vložil vlastní hodnoty a ne prázdné sdílené Client ID rclone.
- **Token expiruje po týdnu** — aplikace pravděpodobně není
  v Personal mode, ale v External/Testing. Vytvoř nový Personal mode
  projekt/klient a remote znovu autorizuj. Pozor: při změně
  Client ID rclone se scope `drive.file` neuvidí zálohy vytvořené
  předchozím Client ID, i když v Drive webu dál existují. Nejdřív
  proto ověř obnovu z webu staženého balíčku, nebo staré balíčky
  vědomě ponech jako ruční archiv.
- **Veřejný klíč chybí** — spusť setup; pokud už existuje soukromý
  klíč na cílové cestě, setup ho nepřepíše.
- **Soukromý klíč k balíčku nepatří** — fingerprint v chybě porovnej
  s fingerprintem veřejného klíče ve stavu zálohy. Jiný klíč zálohu
  nedešifruje.
- **SHA-256 vzdálené zálohy nesedí/chybí** — běh se nepovažuje za
  úspěšný a retence se neprovede. Zkontroluj připojení a zálohu
  zopakuj; lokální šifrovaný balíček zůstává v `data/cloud-export/`.
- **Timer neběží** — zkontroluj
  `systemctl --user status etsybrowser-cloud-backup.timer` a
  `journalctl --user -u etsybrowser-cloud-backup.service`.

## Ověření implementace

Offline testy `tests/test_cloud_backup_sync.py` pokrývají generování
klíčů, šifrování/dešifrování, špatný klíč, poškozený balíček,
vyloučení tajemství, sanitizaci konfigurace, upload s falešným
rclone, ověření SHA-256, retenci, selhání retence, test obnovy,
monitoring, MCP status/dry-run/confirm bránu a dry-run setupu.

Body 19 a 76 se uzavřou až po první skutečné záloze na Google Drive
a úspěšném testu obnovy na kopii na notebooku majitele.
