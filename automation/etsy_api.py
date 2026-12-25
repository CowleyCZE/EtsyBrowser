"""Klient pro Etsy Open API v3 s automatickým obnovováním OAuth tokenu.

Tokeny se načítají ze souboru oauth/etsy_tokens.json (vytváří ho
oauth/get_etsy_token.py). Access token platí cca 1 hodinu, klient ho proto
před každým voláním zkontroluje a v případě potřeby obnoví pomocí refresh
tokenu. Etsy při obnově vrací NOVÝ refresh token, proto se po každé obnově
celý soubor s tokeny bezpečně přepíše.
"""

import contextlib
import logging
import json
import math
import mimetypes
import os
import sys
import time
import unicodedata
import uuid
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

import requests

SCRIPT_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = SCRIPT_DIR.parent

try:
    from src.logger import emit
except ImportError:  # samostatné spuštění mimo kořen projektu: jen tisk do konzole
    def emit(logger_name, level, message, log_dir="logs"):
        print(message)
OAUTH_DIR = PROJECT_ROOT / "oauth"
DEFAULT_TOKEN_FILE = OAUTH_DIR / "etsy_tokens.json"

TOKEN_URL = "https://api.etsy.com/v3/public/oauth/token"
HTTP_TIMEOUT = (5, 30)          # (připojení, čtení) v sekundách
UPLOAD_TIMEOUT = (5, 120)       # nahrávání obrázků je pomalejší
REFRESH_MARGIN_SECONDS = 120    # obnovit token, pokud vyprší dřív než za 2 min
MAX_RETRIES = 3                 # opakování při 429 / 5xx / síťové chybě
FILE_UPLOAD_TIMEOUT = (10, 900)  # digitální soubory až 20 MB; pomalé uploady můžou potřebovat víc než 5 minut
MAX_LISTING_FILE_BYTES = 20 * 1024 * 1024  # limit Etsy na jeden digitální soubor
FILE_UPLOAD_ATTEMPTS = 3                    # opakování při 400 (Etsy endpoint pro soubory je občas nespolehlivý)
FILE_UPLOAD_RETRY_DELAYS = (5, 20, 60)      # čekání mezi pokusy (s)


def _file_upload_timeout() -> Tuple[int, float]:
    """Timeout pro upload digitálních souborů; proměnnou ETSY_FILE_UPLOAD_TIMEOUT (sekundy) lze přepsat."""
    raw = os.getenv("ETSY_FILE_UPLOAD_TIMEOUT")
    try:
        seconds = float(raw) if raw else FILE_UPLOAD_TIMEOUT[1]
    except (TypeError, ValueError):
        seconds = FILE_UPLOAD_TIMEOUT[1]
    return (FILE_UPLOAD_TIMEOUT[0], max(1.0, seconds))


class EtsyAuthError(RuntimeError):
    """Token chybí, je neplatný nebo ho nelze obnovit."""


def _read_env_file(path: Path) -> Dict[str, str]:
    """Jednoduché načtení KEY=VALUE ze souboru .env (bez zápisu do os.environ)."""
    values: Dict[str, str] = {}
    try:
        for raw in path.read_text(encoding="utf-8").splitlines():
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            value = value.strip()
            if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
                value = value[1:-1]
            values[key.strip()] = value
    except OSError:
        pass
    return values



# --- Brány řídicí vrstvy ve výkonném jádře (vylepšení 3) ---
# Přímé API cesty nesmí obcházet schvalovací brány: je-li listing/
# produkt evidován v databázi řídicí vrstvy, aktivace vyžaduje
# publikační bránu (licence + schválení), mazání draftu schválení
# mazání, změna ceny schválení přesné ceny a tvorba draftu
# evidovaného produktu schválení výroby/publikace. Neevidovaná
# položka projde s varováním do logu (evidence k ní neexistuje);
# existující, ale nečitelná databáze akci zablokuje (fail closed).
def _manager_db_path() -> Path:
    raw = (os.getenv("MANAGER_DB_PATH") or "").strip()
    return Path(raw) if raw else PROJECT_ROOT / "data" / "manager.db"


def _evidence_paths():
    """(sklad, registr) pro detekci evidence mimo DB (bod 95).

    Přepisy MANAGER_WAREHOUSE_DIR / MANAGER_LISTING_REGISTRY_PATH
    (hermetické testy), jinak config.json paths.warehouse relativně
    k PROJECT_ROOT, výchozí automation/02_Warehouse a
    data/listing_registry.json.
    """
    warehouse_raw = (os.getenv("MANAGER_WAREHOUSE_DIR") or "").strip()
    if warehouse_raw:
        warehouse = Path(warehouse_raw)
    else:
        warehouse = PROJECT_ROOT / "automation" / "02_Warehouse"
        try:
            cfg = json.loads(
                (PROJECT_ROOT / "config.json").read_text(encoding="utf-8"))
            raw = str((cfg.get("paths") or {}).get("warehouse") or "").strip()
            if raw:
                candidate = Path(raw)
                warehouse = (candidate if candidate.is_absolute()
                             else PROJECT_ROOT / candidate)
        except (OSError, ValueError, AttributeError):
            pass
    registry_raw = (os.getenv("MANAGER_LISTING_REGISTRY_PATH") or "").strip()
    registry = (Path(registry_raw) if registry_raw
                else PROJECT_ROOT / "data" / "listing_registry.json")
    return warehouse, registry


def _local_evidence(sku=None, etsy_listing_id=None):
    """Důvod, proč produkt/listing existuje mimo DB, nebo None.

    Registr: klíč SKU nebo záznam s daným listing_id; poškozený
    registr je evidence (blokovat, ne hádat). Sklad: produktová
    složka Singles/Bundles se jménem SKU nebo SKU_*; bez SKU
    libovolná složka s 03_Metadata/listing_data.json. Prázdné
    Singles/Bundles evidencí nejsou (čerstvá instalace).
    """
    warehouse, registry_path = _evidence_paths()
    if registry_path.is_file():
        try:
            registry = json.loads(registry_path.read_text(encoding="utf-8"))
            listings = registry.get("listings") if isinstance(registry, dict) else None
            if not isinstance(listings, dict):
                return f"registr {registry_path.name} má neočekávaný formát"
            if sku and str(sku) in listings:
                return f"SKU {sku} je v registru {registry_path.name}"
            if etsy_listing_id is not None:
                for entry in listings.values():
                    if isinstance(entry, dict) and str(
                            entry.get("listing_id")) == str(etsy_listing_id):
                        return (f"listing {etsy_listing_id} je v registru "
                                f"{registry_path.name}")
            if sku is None and etsy_listing_id is None and listings:
                return f"registr {registry_path.name} není prázdný"
        except (OSError, ValueError):
            return f"registr {registry_path.name} nelze přečíst"
    for kind in ("Singles", "Bundles"):
        base = warehouse / kind
        if not base.is_dir():
            continue
        try:
            folders = [d for d in base.iterdir() if d.is_dir()]
        except OSError:
            return f"sklad {base} nelze přečíst"
        for folder in folders:
            if sku and (folder.name == str(sku)
                        or folder.name.startswith(f"{sku}_")):
                return f"SKU {sku} je ve skladu ({kind}/{folder.name})"
            if sku is None and etsy_listing_id is None and (
                    folder / "03_Metadata" / "listing_data.json").is_file():
                return f"sklad obsahuje produkt {kind}/{folder.name}"
    return None


def _manager_lookup(etsy_listing_id=None, sku=None):
    """(conn, listing_id, product_id, idea_id, product_sku).

    Bez DB (nebo s prázdnou DB) a bez lokální evidence vrací
    (None, ...) — neevidovaná položka projde s varováním volajícího.
    Chybějící/prázdná DB při existujícím skladu/registru vyhodí
    PermissionError (fail closed, bod 95): smazání DB nesmí tiše
    vypnout brány. Nečitelná existující DB výjimku propouští výš.
    conn volající zavírá.
    """
    db_path = _manager_db_path()
    if not db_path.is_file() or db_path.stat().st_size == 0:
        evidence = _local_evidence(sku=sku, etsy_listing_id=etsy_listing_id)
        if evidence is None and sku is None and etsy_listing_id is None:
            evidence = _local_evidence()
        if evidence is not None:
            raise PermissionError(
                f"databáze řídicí vrstvy chybí ({db_path}), ale {evidence}; "
                "akce je zablokována — nejdřív importuj produkty do "
                "řídicí vrstvy nebo zkontroluj MANAGER_DB_PATH")
        return None, None, None, None, None
    if str(PROJECT_ROOT) not in sys.path:
        sys.path.insert(0, str(PROJECT_ROOT))
    from manager import db as manager_db
    manager_db.migrate(db_path)
    conn = manager_db.connect(db_path)
    try:
        listing_id = product_id = idea_id = product_sku = None
        if etsy_listing_id is not None:
            try:
                row = conn.execute(
                    "SELECT l.id, l.product_id, p.idea_id, p.sku "
                    "FROM listings l JOIN products p ON p.id = l.product_id "
                    "WHERE l.etsy_listing_id = ?",
                    (int(etsy_listing_id),)).fetchone()
            except (TypeError, ValueError):
                row = None
            if row:
                listing_id, product_id, idea_id, product_sku = row
        if product_id is None and sku:
            row = conn.execute(
                "SELECT id, idea_id, sku FROM products WHERE sku = ?",
                (str(sku),)).fetchone()
            if row:
                product_id, idea_id, product_sku = row
                found = conn.execute(
                    "SELECT id FROM listings WHERE product_id = ? "
                    "ORDER BY id LIMIT 1", (product_id,)).fetchone()
                listing_id = found[0] if found else None
        return conn, listing_id, product_id, idea_id, product_sku
    except Exception:
        conn.close()
        raise


def _draft_approval_ok(conn, listing_id, product_id, idea_id) -> bool:
    """Schválení výroby/publikace pro draft a jeho uploady.

    Při create/upload se nespotřebovává (spotřebuje ho až publikace),
    proto legitimní tok create → upload souborů/obrázků projde
    opakovaně po celou platnost schválení.
    """
    from manager import audit
    return bool(
        (idea_id is not None and audit.has_approval(
            conn, approval_type="production",
            entity_type="product_ideas", entity_id=idea_id))
        or (listing_id is not None and audit.has_approval(
            conn, approval_type="publication",
            entity_type="listings", entity_id=listing_id)))


def _generation_draft_blockers(conn, product_id, description=None) -> list:
    """Blokery publikovatelného draftu přímého generování (bod 125)."""
    if conn is None or product_id is None:
        return []
    from manager import generation_evidence

    return generation_evidence.publishable_draft_blockers(
        conn, product_id, description=description)


def _record_pending_sync(action: str, detail: dict, error) -> None:
    """Reconciliační záznam po úspěšné API akci a selhané evidenci (107).

    Etsy už je změněné, lokální evidence ne: místo tichého nesouladu
    (a tiše znovu použitelného schválení) vznikne pending-sync záznam
    vedle DB. Selhání samotného záznamu se jen zaloguje – původní
    výsledek API akce se nemění.
    """
    try:
        if str(PROJECT_ROOT) not in sys.path:
            sys.path.insert(0, str(PROJECT_ROOT))
        from manager import pending_sync

        entry = pending_sync.record_pending_sync(
            action, detail, error=error, db_path=_manager_db_path())
        emit("etsy_api", logging.ERROR,
             f"🧾 Vznikl pending-sync záznam {entry['id']} ({action}) "
             f"v {entry['path']}; reconciliaci proveď před další "
             "akcí s listingem, schválení znovu nepoužívej.")
    except Exception as exc:  # noqa: BLE001 - nesmí shodit API výsledek
        emit("etsy_api", logging.ERROR,
             f"❌ Pending-sync záznam ({action}) se nepodařilo "
             f"zapsat: {exc}; nesoulad evidence srovnej ručně.")

def _gate_blocked(action: str, reason: str) -> None:
    emit("etsy_api", logging.ERROR,
         f"⛔ {action} odmítnuto bránou řídicí vrstvy: {reason}")


@contextlib.contextmanager
def _token_file_lock(token_file: Path):
    """Mezprocesový zámek obnovy tokenů (GUI+MCP+CLI, bod 98).

    Zámkový soubor vedle tokenů vzniká rovnou s právy 0600; zámek drží
    flock (POSIX) resp. msvcrt.locking (Windows) po celou dobu
    načtení → obnovy → uložení, takže dva procesy neobnoví současně
    a rotovaný refresh token jednoho nezneplatní druhý.
    """
    token_file.parent.mkdir(parents=True, exist_ok=True)
    lock_path = token_file.with_suffix(token_file.suffix + ".lock")
    fd = os.open(lock_path, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        if os.name == "posix":
            os.fchmod(fd, 0o600)
            import fcntl
            fcntl.flock(fd, fcntl.LOCK_EX)
        else:
            import msvcrt
            msvcrt.locking(fd, msvcrt.LK_LOCK, 1)
        yield
    finally:
        try:
            if os.name == "posix":
                import fcntl
                fcntl.flock(fd, fcntl.LOCK_UN)
            else:
                import msvcrt
                msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
        except OSError:
            pass
        os.close(fd)


def _atomic_write_private(path: Path, text: str) -> None:
    """Atomický zápis tajemství: unikátní tmp rovnou 0600 + fsync + replace."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.tmp-{os.getpid()}-{uuid.uuid4().hex}")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        tmp.replace(path)
        if os.name == "posix":
            os.chmod(path, 0o600)
            dir_fd = os.open(path.parent, os.O_RDONLY)
            try:
                os.fsync(dir_fd)
            finally:
                os.close(dir_fd)
    except BaseException:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        raise

class EtsyClient:
    """Klient pro komunikaci s Etsy API v3.

    Zpětně kompatibilní: EtsyClient(api_key, shop_id, access_token) stále funguje
    (token se pak neobnovuje). Doporučené je EtsyClient.from_env(), které
    používá oauth/etsy_tokens.json a automatické obnovování.
    """

    BASE_URL = "https://openapi.etsy.com/v3"

    def __init__(
        self,
        api_key: str,
        shop_id: str,
        access_token: Optional[str] = None,
        shared_secret: Optional[str] = None,
        token_file: Optional[os.PathLike] = None,
    ):
        self.api_key = api_key
        self.shop_id = shop_id
        self.shared_secret = shared_secret
        self.token_file = Path(token_file) if token_file else DEFAULT_TOKEN_FILE
        self._tokens: Dict[str, Any] = {}
        self._taxonomy_cache: Optional[list] = None

        self._load_tokens_from_file()
        if not self._tokens.get("access_token") and access_token:
            # Ruční token bez refresh_tokenu - platí jen do vypršení
            self._tokens = {"access_token": access_token}

    # ------------------------------------------------------------------
    # Vytvoření z prostředí
    # ------------------------------------------------------------------
    @classmethod
    def from_env(cls) -> "EtsyClient":
        """Vytvoří klienta z .env / proměnných prostředí a tokenů z oauth/etsy_tokens.json."""
        oauth_env = _read_env_file(OAUTH_DIR / ".env")

        api_key = os.getenv("ETSY_API_KEY") or oauth_env.get("ETSY_API_KEY", "")
        shared_secret = os.getenv("ETSY_SHARED_SECRET") or oauth_env.get("ETSY_SHARED_SECRET")
        shop_id = os.getenv("ETSY_SHOP_ID", "")
        token_file = os.getenv("ETSY_TOKEN_FILE")
        access_token = os.getenv("ETSY_ACCESS_TOKEN")

        if not api_key:
            raise EtsyAuthError("Chybí ETSY_API_KEY (.env nebo oauth/.env).")
        if not shop_id:
            raise EtsyAuthError("Chybí ETSY_SHOP_ID v .env (zjistí ho oauth/get_etsy_token.py).")

        return cls(api_key, shop_id, access_token, shared_secret, token_file)

    # ------------------------------------------------------------------
    # Správa tokenů
    # ------------------------------------------------------------------
    def _load_tokens_from_file(self) -> None:
        try:
            data = json.loads(self.token_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        if isinstance(data, dict) and data.get("access_token"):
            self._tokens = data

    def _save_tokens(self) -> None:
        """Atomicky přepíše soubor s tokeny (tmp rovnou 0600, fsync, bod 98)."""
        try:
            _atomic_write_private(
                self.token_file,
                json.dumps(self._tokens, ensure_ascii=False, indent=2) + "\n")
        except OSError as exc:
            raise EtsyAuthError(f"Nelze uložit obnovené tokeny do {self.token_file}: {exc}") from exc

    def _token_is_fresh(self) -> bool:
        expires_at = self._tokens.get("expires_at_unix")
        if not isinstance(expires_at, (int, float)):
            return True  # neznámá expirace (ruční token) - zkusíme a při 401 obnovíme
        return time.time() < expires_at - REFRESH_MARGIN_SECONDS

    def refresh_access_token(self, force: bool = False,
                             stale_access_token: Optional[str] = None) -> None:
        """Vymění refresh token za nový access + refresh token a uloží je.

        Celá obnova běží pod mezprocesovým zámkem (bod 98): druhý
        proces po uvolnění zámku načte čerstvé tokeny ze souboru
        a endpoint už nevolá. ``force=True`` obnoví i zdánlivě čerstvý
        token (po HTTP 401); ``stale_access_token`` je token, který
        401 způsobil — když mezitím jiný proces token vyměnil, force
        obnova se přeskočí, aby se nerotovalo zbytečně dvakrát.
        """
        with _token_file_lock(self.token_file):
            self._load_tokens_from_file()
            if stale_access_token and self.access_token \
                    and self.access_token != stale_access_token \
                    and self._token_is_fresh():
                return  # jiný proces už obnovil po našem 401
            if self._token_is_fresh() and not force:
                return
            refresh_token = self._tokens.get("refresh_token")
            if not refresh_token:
                raise EtsyAuthError(
                    "Chybí refresh_token. Spusť znovu: python3 oauth/get_etsy_token.py"
                )
            try:
                response = requests.post(
                    TOKEN_URL,
                    data={
                        "grant_type": "refresh_token",
                        "client_id": self.api_key,
                        "refresh_token": refresh_token,
                    },
                    timeout=HTTP_TIMEOUT,
                )
            except requests.RequestException as exc:
                raise EtsyAuthError(f"Nepodařilo se spojit s Etsy při obnově tokenu: {exc}") from exc
            if not response.ok:
                raise EtsyAuthError(
                    f"Etsy odmítlo obnovu tokenu (HTTP {response.status_code}): {response.text[:300]}. "
                    "Pokud refresh token vypršel (90 dní), spusť: python3 oauth/get_etsy_token.py"
                )
            try:
                new = response.json()
                access = new["access_token"]
                new_refresh = new.get("refresh_token") or refresh_token
            except (ValueError, KeyError) as exc:
                raise EtsyAuthError("Etsy vrátilo neplatnou odpověď při obnově tokenu.") from exc
            expires_in = new.get("expires_in")
            try:
                expires_at = int(time.time()) + int(expires_in)
            except (TypeError, ValueError):
                expires_at = None
            self._tokens.update(
                {
                    "access_token": access,
                    "refresh_token": new_refresh,
                    "expires_in": expires_in,
                    "expires_at_unix": expires_at,
                    "token_type": new.get("token_type") or "Bearer",
                }
            )
            self._save_tokens()
            emit("etsy_api", logging.INFO, "🔑 Etsy access token byl automaticky obnoven.")

    def _ensure_token(self) -> None:
        if not self._tokens.get("access_token"):
            raise EtsyAuthError("Žádný Etsy token. Spusť: python3 oauth/get_etsy_token.py")
        if not self._token_is_fresh():
            self.refresh_access_token()

    @property
    def access_token(self) -> str:
        return self._tokens.get("access_token", "")

    def _headers(self) -> Dict[str, str]:
        key = f"{self.api_key}:{self.shared_secret}" if self.shared_secret else self.api_key
        return {"x-api-key": key, "Authorization": f"Bearer {self.access_token}"}

    # ------------------------------------------------------------------
    # HTTP vrstva (timeout, retry, obnova tokenu při 401)
    # ------------------------------------------------------------------
    # Metody, jejichž opakování nevytvoří duplicitu (bod 97). POST
    # (create draftu, upload) se opakuje jen při 429, kdy Etsy
    # požadavek před zpracováním odmítlo, a po 401 s obnoveným
    # tokenem (požadavek nebyl autorizován, tedy ani zpracován).
    _RETRY_SAFE_METHODS = frozenset({"GET", "HEAD", "PUT", "PATCH", "DELETE"})

    def _request(self, method: str, url: str, timeout=HTTP_TIMEOUT, **kwargs) -> requests.Response:
        self._ensure_token()
        refreshed_on_401 = False
        last_exc: Optional[Exception] = None
        safe = str(method).upper() in self._RETRY_SAFE_METHODS

        for attempt in range(1, MAX_RETRIES + 1):
            try:
                response = requests.request(
                    method, url, headers=self._headers(), timeout=timeout, **kwargs
                )
            except requests.RequestException as exc:
                last_exc = exc
                if not safe or attempt == MAX_RETRIES:
                    raise
                time.sleep(2 ** attempt)
                continue

            if response.status_code == 401 and not refreshed_on_401 and self._tokens.get("refresh_token"):
                refreshed_on_401 = True
                # Vynutit obnovu i když lokálně token vypadá platně (bod 98).
                self.refresh_access_token(
                    force=True, stale_access_token=self.access_token)
                continue

            retryable = response.status_code == 429 or (
                safe and response.status_code >= 500)
            if retryable and attempt < MAX_RETRIES:
                retry_after = response.headers.get("Retry-After", "")
                delay = int(retry_after) if str(retry_after).isdigit() else 2 ** attempt
                time.sleep(min(delay, 60))
                continue

            return response

        if last_exc:
            raise last_exc
        raise RuntimeError("Etsy request selhal bez odpovědi.")

    # ------------------------------------------------------------------
    # API metody
    # ------------------------------------------------------------------
    def get_shop_info(self) -> Optional[Dict[Any, Any]]:
        """Získá základní informace o obchodě pro ověření spojení."""
        url = f"{self.BASE_URL}/application/shops/{self.shop_id}"
        try:
            response = self._request("GET", url)
            if response.status_code == 200:
                return response.json()
            emit("etsy_api", logging.ERROR, f"❌ Chyba při získávání informací o obchodě: {response.status_code} - {response.text}")
            return None
        except (EtsyAuthError, requests.RequestException) as e:
            emit("etsy_api", logging.ERROR, f"❌ Chyba při komunikaci s Etsy: {e}")
            return None

    # Pole, která smí vytvoření draftu poslat na Etsy (bod 95).
    # state sem nepatří: draft vzniká vždy jako draft a aktivace
    # jde výhradně přes update_listing_state a publikační bránu.
    CREATABLE_LISTING_FIELDS = (
        "quantity", "title", "description", "price", "who_made",
        "when_made", "taxonomy_id", "type", "is_supply", "tags",
        "materials", "shop_section_id", "should_auto_renew",
    )

    @staticmethod
    def _validate_create_payload(data: Dict[str, Any]) -> Optional[str]:
        """Validace ceny/titulku/množství před vytvořením draftu (bod 97).

        Vrací český důvod odmítnutí, nebo None. Nevalidní data se na
        Etsy vůbec neposílají (žádný poloviční draft z chyby 400).
        """
        title = str(data.get("title") or "").strip()
        if not title:
            return "chybí titulek listingu"
        if len(title) > 140:
            return f"titulek má {len(title)} znaků, Etsy povoluje max. 140"
        try:
            price = float(data.get("price"))
        except (TypeError, ValueError):
            return f"cena není číslo: {data.get('price')!r}"
        if not math.isfinite(price) or price < 0.2:
            return f"cena musí být alespoň 0.20 (zadáno {price})"
        quantity = data.get("quantity", 999)
        try:
            quantity_value = int(quantity)
        except (TypeError, ValueError):
            return f"množství není celé číslo: {quantity!r}"
        if quantity_value < 1:
            return "množství musí být alespoň 1"
        tags = data.get("tags")
        if tags is not None:
            tag_list = ([tag.strip() for tag in str(tags).split(",")]
                        if isinstance(tags, str) else list(tags))
            tag_list = [tag for tag in tag_list if str(tag).strip()]
            if len(tag_list) > 13:
                return f"tagů je {len(tag_list)}, Etsy povoluje max. 13"
            if any(len(str(tag)) > 20 for tag in tag_list):
                return "některý tag má víc než 20 znaků"
        return None

    def _find_created_draft(self, sku: str, title: str):
        """Dohledá draft po nejistém create (bod 97) podle SKU/titulku.

        Vrací listing_id právě jednoho shodného draftu, jinak None
        (žádný, víc shod, nebo se seznam draftů nepodařilo načíst —
        volající pak hlásí nejistý stav a create neopakuje).
        """
        matches = []
        offset = 0
        for _page in range(10):  # max. 1000 draftů, pak nejistý stav
            listings = self.get_shop_listings(
                state="draft", limit=100, offset=offset)
            if listings is None:
                return None
            for listing in listings:
                if not isinstance(listing, dict):
                    continue
                skus = listing.get("sku") or []
                if isinstance(skus, str):
                    skus = [skus]
                if sku and str(sku) in [str(s) for s in skus]:
                    matches.append(listing.get("listing_id"))
                elif title and str(listing.get("title") or "").strip() == title:
                    matches.append(listing.get("listing_id"))
            if len(listings) < 100:
                break
            offset += 100
        unique = {match for match in matches if match}
        return unique.pop() if len(unique) == 1 else None

    def _record_created_draft(self, sku: str, listing_id) -> None:
        """Zapíše ověřenou vazbu právě vzniklého/dohledaného draftu do DB."""
        try:
            conn, _lid, product_id, _iid, _psku = _manager_lookup(sku=sku)
            if conn is not None:
                try:
                    if product_id is not None and listing_id:
                        from manager import listing_links
                        listing_links.record_api_upload(conn, sku, listing_id)
                        conn.commit()
                finally:
                    conn.close()
        except Exception as exc:  # noqa: BLE001 - draft už existuje
            emit("etsy_api", logging.WARNING,
                 f"⚠️ Ověřenou vazbu draftu {listing_id} se "
                 f"nepodařilo zapsat do databáze ({exc}); "
                 "vazbu drží metadata a registr, synchronizace "
                 "ji ověří dodatečně.")
            _record_pending_sync(
                "create_listing_evidence",
                {"sku": sku, "etsy_listing_id": listing_id,
                 "expected": "listings vazba api_upload/draft"},
                exc)

    def create_listing(self, data: Dict[str, Any],
                       sku: Optional[str] = None) -> Optional[str]:
        """Vytvoří nový listing jako draft (fail closed, bod 95).

        SKU je povinné (parametr, nebo data["sku"] jen pro bránu —
        na Etsy se neposílá): bez něj nelze poznat evidovaný produkt
        a brána by šla obejít vynecháním identifikace. Nepovolená
        pole vč. state se odmítnou celá. Evidovaný produkt vyžaduje
        schválení výroby/publikace; produkt jen ve skladu/registru
        (ne v DB) se blokuje do importu; zcela neevidovaný projde
        s varováním.
        """
        data_sku = str(data.get("sku") or "").strip()
        sku = str(sku or "").strip()
        if sku and data_sku and sku != data_sku:
            _gate_blocked("Vytvoření draftu",
                          f"SKU parametr {sku} nesouhlasí s data sku {data_sku}")
            return None
        sku = sku or data_sku
        if not sku:
            _gate_blocked("Vytvoření draftu",
                          "chybí SKU produktu; bez něj nelze ověřit "
                          "evidenci a schválení majitele")
            return None
        payload = {k: v for k, v in data.items() if k != "sku"}
        unknown = sorted(set(payload) - set(self.CREATABLE_LISTING_FIELDS))
        if unknown:
            _gate_blocked("Vytvoření draftu",
                          f"nepovolená pole: {', '.join(unknown)} "
                          "(stav listingu se mění jen přes "
                          "update_listing_state a publikační bránu)")
            return None
        data = payload
        invalid = self._validate_create_payload(data)
        if invalid:
            _gate_blocked("Vytvoření draftu", invalid)
            return None
        try:
            conn, listing_id, product_id, idea_id, _psku = _manager_lookup(sku=sku)
        except Exception as exc:  # noqa: BLE001 - fail closed
            _gate_blocked("Vytvoření draftu",
                          f"databázi řídicí vrstvy nelze přečíst ({exc})")
            return None
        if conn is not None:
            try:
                if product_id is not None:
                    if not _draft_approval_ok(conn, listing_id, product_id, idea_id):
                        _gate_blocked(
                            "Vytvoření draftu",
                            f"produkt {sku} je evidován a chybí platné "
                            "schválení výroby/publikace majitelem")
                        return None
                    generation_blockers = _generation_draft_blockers(
                        conn, product_id, data.get("description"))
                    if generation_blockers:
                        _gate_blocked(
                            "Vytvoření draftu",
                            "publikovatelný draft přímého generování "
                            "nemá úplnou evidenci: "
                            + "; ".join(generation_blockers))
                        return None
                else:
                    evidence = _local_evidence(sku=sku)
                    if evidence is not None:
                        _gate_blocked(
                            "Vytvoření draftu",
                            f"{evidence}, ale produkt není v databázi "
                            "řídicí vrstvy; nejdřív ho importuj, ať "
                            "platí schvalovací brány")
                        return None
                    emit("etsy_api", logging.WARNING,
                         f"⚠️ Draft pro SKU {sku}: produkt není v evidenci "
                         "řídicí vrstvy, brána se neuplatní.")
            finally:
                conn.close()
        url = f"{self.BASE_URL}/application/shops/{self.shop_id}/listings"
        title = str(data.get("title") or "").strip()
        try:
            response = self._request("POST", url, data=data)
        except (EtsyAuthError, requests.RequestException) as e:
            # Síťová chyba/401 po odeslání: draft mohl vzniknout.
            # Create se NEopakuje (duplicita, bod 97) — nejdřív se
            # dohledá podle SKU/titulku, jinak nejistý stav.
            found = None
            if not isinstance(e, EtsyAuthError):
                found = self._find_created_draft(sku, title)
            if found:
                emit("etsy_api", logging.WARNING,
                     f"⚠️ Odpověď na vytvoření draftu se ztratila ({e}), "
                     f"ale draft {found} na Etsy existuje (dohledán podle "
                     "SKU/titulku); druhý se nevytváří.")
                self._record_created_draft(sku, found)
                return found
            emit("etsy_api", logging.ERROR,
                 f"❌ Nejistý stav vytvoření draftu pro SKU {sku}: {e}. "
                 "Draft mohl na Etsy vzniknout, ale nepodařilo se ho "
                 "dohledat podle SKU/titulku. NENAHRÁVEJ produkt znovu; "
                 "zkontroluj drafty v Etsy Shop Manageru a vazbu "
                 "případně zapiš ručně.")
            _record_pending_sync(
                "create_listing_uncertain",
                {"sku": sku, "title": title,
                 "expected": "ověřit existenci draftu na Etsy, "
                             "nenahrávat znovu"},
                e)
            return None
        if response.status_code == 201:
            listing_id = response.json().get("listing_id")
            emit("etsy_api", logging.INFO, f"✅ Listing vytvořen! ID: {listing_id}")
            self._record_created_draft(sku, listing_id)
            return listing_id
        if response.status_code >= 500:
            # 500 po zpracování mohla draft vytvořit (bod 97).
            found = self._find_created_draft(sku, title)
            if found:
                emit("etsy_api", logging.WARNING,
                     f"⚠️ Etsy vrátilo {response.status_code} při vytváření "
                     f"draftu, ale draft {found} existuje (dohledán podle "
                     "SKU/titulku); druhý se nevytváří.")
                self._record_created_draft(sku, found)
                return found
            emit("etsy_api", logging.ERROR,
                 f"❌ Nejistý stav vytvoření draftu pro SKU {sku}: Etsy "
                 f"vrátilo {response.status_code} a draft se nepodařilo "
                 "dohledat podle SKU/titulku. NENAHRÁVEJ produkt znovu; "
                 "zkontroluj drafty v Etsy Shop Manageru.")
            _record_pending_sync(
                "create_listing_uncertain",
                {"sku": sku, "title": title,
                 "http_status": response.status_code,
                 "expected": "ověřit existenci draftu na Etsy, "
                             "nenahrávat znovu"},
                f"Etsy HTTP {response.status_code}")
            return None
        emit("etsy_api", logging.ERROR, f"❌ Chyba při vytváření listingu: {response.status_code} - {response.text}")
        return None

    def _upload_gate(self, listing_id, sku, action: str) -> bool:
        """Brána uploadu obrázků/souborů (bod 95), před jakýmkoli HTTP.

        Evidovaný produkt vyžaduje totéž schválení jako vytvoření
        draftu (nespotřebovává se, takže tok create → upload i retry
        projdou; po publikaci je schválení spotřebované a další
        upload vyžaduje nové schválení majitele). Listing/SKU jen
        ve skladu/registru se blokuje do importu, zcela neznámý
        projde s varováním (ruční draft mimo evidenci).
        """
        try:
            conn, internal_id, product_id, idea_id, product_sku = \
                _manager_lookup(etsy_listing_id=listing_id, sku=sku)
        except Exception as exc:  # noqa: BLE001 - fail closed
            _gate_blocked(action, f"databázi řídicí vrstvy nelze přečíst ({exc})")
            return False
        if conn is None:
            return True
        try:
            if product_id is not None:
                if sku and product_sku and str(sku) != str(product_sku):
                    _gate_blocked(
                        action,
                        f"listing {listing_id} patří produktu "
                        f"{product_sku}, ne {sku}")
                    return False
                if not _draft_approval_ok(conn, internal_id, product_id, idea_id):
                    _gate_blocked(
                        action,
                        f"produkt {product_sku or sku} je evidován a chybí "
                        "platné schválení výroby/publikace majitelem "
                        "(po publikaci je potřeba nové schválení)")
                    return False
                description = None
                if internal_id is not None:
                    row = conn.execute(
                        "SELECT description FROM listings WHERE id = ?",
                        (internal_id,)).fetchone()
                    description = row[0] if row else None
                generation_blockers = _generation_draft_blockers(
                    conn, product_id, description)
                if generation_blockers:
                    _gate_blocked(
                        action,
                        "publikovatelný draft přímého generování nemá "
                        "úplnou evidenci: "
                        + "; ".join(generation_blockers))
                    return False
                return True
            evidence = _local_evidence(sku=sku, etsy_listing_id=listing_id)
            if evidence is not None:
                _gate_blocked(
                    action,
                    f"{evidence}, ale není v databázi řídicí vrstvy; "
                    "nejdřív importuj produkty, ať platí schvalovací brány")
                return False
            emit("etsy_api", logging.WARNING,
                 f"⚠️ {action} listingu {listing_id}: není v evidenci "
                 "řídicí vrstvy, brána se neuplatní.")
            return True
        finally:
            conn.close()

    def upload_listing_image(self, listing_id: str, image_path: str, rank: int = 1,
                             *, sku: Optional[str] = None) -> bool:
        """Nahraje obrázek k existujícímu listingu.

        Args:
            listing_id: ID listingu
            image_path: Cesta k souboru s obrázkem
            rank: Pořadí obrázku (1 je hlavní)
            sku: SKU produktu pro bránu řídicí vrstvy (bod 95)
        """
        if not self._upload_gate(listing_id, sku, "Nahrání obrázku"):
            return False
        url = f"{self.BASE_URL}/application/shops/{self.shop_id}/listings/{listing_id}/images"
        try:
            # Obsah načteme do paměti, aby šel požadavek bezpečně opakovat (retry)
            with open(image_path, "rb") as img_file:
                content = img_file.read()
        except OSError as e:
            emit("etsy_api", logging.ERROR, f"❌ Nelze přečíst obrázek {image_path}: {e}")
            return False

        try:
            response = self._request(
                "POST",
                url,
                timeout=UPLOAD_TIMEOUT,
                files={"image": (os.path.basename(image_path), content)},
                data={"rank": rank},
            )
            if response.status_code == 201:
                emit("etsy_api", logging.INFO, f"✅ Obrázek {os.path.basename(image_path)} nahrán.")
                return True
            emit("etsy_api", logging.ERROR, f"❌ Chyba při nahrávání obrázku: {response.status_code} - {response.text}")
            return False
        except (EtsyAuthError, requests.RequestException) as e:
            emit("etsy_api", logging.ERROR, f"❌ Chyba při nahrávání obrázku: {e}")
            return False

    def upload_listing_file(self, listing_id: str, file_path: str, rank: int = 1,
                            *, sku: Optional[str] = None) -> bool:
        """Nahraje digitální soubor (to, co kupující dostane ke stažení) k listingu.

        Etsy limity: max. 5 souborů na listing, každý max. 20 MB.
        Endpoint pro soubory občas vrátí 400 "An error ocurred while
        uploading your file, please try again." i pro zcela platný požadavek
        (typicky krátce po vytvoření listingu), proto se pokusy opakují s
        časovým odstupem a po každé chybě se ověří, zda soubor na listingu
        náhodou přesto není. sku je pro bránu řídicí vrstvy (bod 95).
        """
        if not self._upload_gate(listing_id, sku, "Nahrání digitálního souboru"):
            return False
        try:
            size = os.path.getsize(file_path)
        except OSError as e:
            emit("etsy_api", logging.ERROR, f"❌ Nelze přečíst soubor {file_path}: {e}")
            return False
        if size > MAX_LISTING_FILE_BYTES:
            emit("etsy_api", logging.ERROR, f"❌ Soubor {os.path.basename(file_path)} má {size / 1024 / 1024:.1f} MB (limit Etsy je 20 MB).")
            return False

        url = f"{self.BASE_URL}/application/shops/{self.shop_id}/listings/{listing_id}/files"
        name = os.path.basename(file_path)
        existing = self.get_listing_files(listing_id)
        before = len(existing) if existing is not None else None
        if existing and any(str(f.get("filename", "")) == name for f in existing):
            emit("etsy_api", logging.INFO, f"ℹ️ Digitální soubor {name} už na listingu je, přeskočen.")
            return True
        try:
            with open(file_path, "rb") as fh:
                content = fh.read()
        except OSError as e:
            emit("etsy_api", logging.ERROR, f"❌ Nelze přečíst soubor {file_path}: {e}")
            return False

        mime = mimetypes.guess_type(name)[0] or "application/octet-stream"
        # První pokus s původním názvem; při diakritice v názvu i pokus s ASCII názvem.
        ascii_name = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode("ascii") or "file.zip"
        upload_names = [name] if ascii_name == name else [name, ascii_name]

        attempt_no = 0
        for upload_name in upload_names:
            for _ in range(FILE_UPLOAD_ATTEMPTS):
                if attempt_no > 0:
                    wait = FILE_UPLOAD_RETRY_DELAYS[min(attempt_no - 1, len(FILE_UPLOAD_RETRY_DELAYS) - 1)]
                    emit("etsy_api", logging.INFO, f"⏳ Opakuji nahrávání digitálního souboru (pokus {attempt_no + 1}) za {wait} s...")
                    time.sleep(wait)
                attempt_no += 1
                try:
                    response = self._request(
                        "POST",
                        url,
                        timeout=_file_upload_timeout(),
                        files={"file": (upload_name, content, mime)},
                        data={"name": upload_name, "rank": rank},
                    )
                except (EtsyAuthError, requests.RequestException) as e:
                    emit("etsy_api", logging.ERROR, f"❌ Chyba při nahrávání souboru: {e}")
                    response = None
                if response is not None and response.status_code == 201:
                    emit("etsy_api", logging.INFO, f"✅ Digitální soubor {upload_name} nahrán.")
                    return True
                if response is not None:
                    emit("etsy_api", logging.WARNING, f"⚠️ Etsy vrátilo {response.status_code} při nahrávání souboru: {response.text[:200]}")
                # Etsy API někdy vrátí chybu, ale soubor přesto uloží - ověřit přímo na listingu
                time.sleep(3)
                after = self.get_listing_files(listing_id)
                if after is None:
                    # Nelze ověřit, zda soubor na listingu není: další
                    # pokus by mohl vytvořit duplicitu (bod 97).
                    emit("etsy_api", logging.ERROR,
                         f"❌ Nejistý stav nahrání souboru {name}: Etsy "
                         "neumožnilo ověřit soubory listingu, upload se "
                         "neopakuje. Zkontroluj draft na Etsy ručně.")
                    return False
                if after is not None and (
                    any(str(f.get("filename", "")) in (name, upload_name) for f in after)
                    or (before is not None and len(after) > before)
                ):
                    emit("etsy_api", logging.INFO, f"✅ Digitální soubor {name} je na listingu (ověřeno), chybu Etsy ignoruji.")
                    return True
        emit("etsy_api", logging.ERROR, f"❌ Digitální soubor {name} se nepodařilo nahrát.")
        return False

    def request_json(self, method: str, path: str, **kwargs) -> dict:
        """JSON požadavek na relativní Etsy API cestu (body 139/142).

        Chybu vrací jako výjimku se statusem, aby volající mohl
        rozlišit chybějící OAuth scope od prázdného výsledku a nic
        si nevymýšlel. Cesta musí být relativní k BASE_URL.
        """
        if not str(path).startswith("/application/"):
            raise ValueError("Etsy API cesta musí začínat /application/.")
        response = self._request(method, f"{self.BASE_URL}{path}", **kwargs)
        if response.status_code >= 400:
            error = RuntimeError(
                f"Etsy API HTTP {response.status_code}: "
                f"{response.text[:300]}")
            error.status_code = response.status_code  # type: ignore[attr-defined]
            raise error
        if not response.content:
            return {}
        payload = response.json()
        return payload if isinstance(payload, dict) else {"results": payload}

    def delete_listing_image(self, listing_id: str, image_id: str) -> bool:
        """Smaže obrázek listingu; oprávnění řeší úzká brána bodu 142."""
        url = (f"{self.BASE_URL}/application/shops/{self.shop_id}"
               f"/listings/{listing_id}/images/{image_id}")
        try:
            return self._request("DELETE", url).status_code in (200, 204)
        except (EtsyAuthError, requests.RequestException):
            return False

    def delete_listing_file(self, listing_id: str, file_id: str) -> bool:
        """Smaže digitální soubor listingu; oprávnění řeší bod 142."""
        url = (f"{self.BASE_URL}/application/shops/{self.shop_id}"
               f"/listings/{listing_id}/files/{file_id}")
        try:
            return self._request("DELETE", url).status_code in (200, 204)
        except (EtsyAuthError, requests.RequestException):
            return False

    def rerank_listing_image(self, listing_id: str, image_id: str,
                             rank: int) -> bool:
        """Změní pořadí existujícího obrázku bez nového uploadu."""
        url = (f"{self.BASE_URL}/application/shops/{self.shop_id}"
               f"/listings/{listing_id}/images")
        try:
            response = self._request(
                "POST", url,
                data={"listing_image_id": image_id, "rank": int(rank)})
            return response.status_code in (200, 201)
        except (EtsyAuthError, requests.RequestException, ValueError):
            return False

    def get_listing_inventory(self, listing_id: str) -> Optional[dict]:
        """Inventory/variations listingu, None při chybě API."""
        try:
            return self.request_json(
                "GET", f"/application/listings/{listing_id}/inventory")
        except Exception:  # noqa: BLE001 - volající hlásí unknown
            return None

    def update_listing_inventory(self, listing_id: str,
                                 products: list) -> bool:
        """Nahradí inventory; cenu předem hlídá politika bodu 141/142."""
        try:
            self.request_json(
                "PUT", f"/application/listings/{listing_id}/inventory",
                json={"products": products})
            return True
        except Exception:  # noqa: BLE001 - výsledek je poctivě False
            return False

    def get_listing_files(self, listing_id: str) -> Optional[list]:
        """Vrátí seznam digitálních souborů listingu (None při chybě)."""
        url = f"{self.BASE_URL}/application/shops/{self.shop_id}/listings/{listing_id}/files"
        try:
            response = self._request("GET", url)
            if response.status_code == 200:
                return response.json().get("results", [])
        except (EtsyAuthError, requests.RequestException, ValueError):
            pass
        return None

    def update_listing_state(self, listing_id: str, state: str) -> bool:
        """Změní stav listingu (např. 'active' pro zveřejnění, 'draft' pro skrytí).

        Aktivace evidovaného listingu prochází publikační bránou
        (licence + schválení publikace) a po úspěchu schválení
        spotřebuje; neevidovaný listing projde s varováním.
        """
        conn = internal_listing_id = None
        if state != "active":
            # I neaktivní změna stavu musí respektovat chybějící DB
            # při existujícím skladu/registru (fail closed, bod 95).
            try:
                check_conn, *_ = _manager_lookup(etsy_listing_id=listing_id)
            except Exception as exc:  # noqa: BLE001 - fail closed
                _gate_blocked("Změna stavu listingu",
                              f"databázi řídicí vrstvy nelze přečíst ({exc})")
                return False
            if check_conn is not None:
                check_conn.close()
        if state == "active":
            try:
                conn, internal_listing_id, _pid, _iid, _psku = _manager_lookup(
                    etsy_listing_id=listing_id)
            except Exception as exc:  # noqa: BLE001 - fail closed
                _gate_blocked("Aktivace listingu",
                              f"databázi řídicí vrstvy nelze přečíst ({exc})")
                return False
            if conn is not None and internal_listing_id is not None:
                from manager import publication
                try:
                    publication.assert_can_publish(conn, internal_listing_id)
                except PermissionError as exc:
                    conn.close()
                    _gate_blocked("Aktivace listingu", str(exc))
                    return False
            elif conn is not None:
                emit("etsy_api", logging.WARNING,
                     f"⚠️ Aktivace listingu {listing_id}: listing není "
                     "v evidenci řídicí vrstvy, publikační brána se "
                     "neuplatní.")
        url = f"{self.BASE_URL}/application/shops/{self.shop_id}/listings/{listing_id}"
        try:
            response = self._request("PATCH", url, data={"state": state})
            if response.status_code == 200:
                emit("etsy_api", logging.INFO, f"✅ Listing {listing_id} má nyní stav '{state}'.")
                if conn is not None and internal_listing_id is not None:
                    try:
                        from manager import publication
                        publication.mark_listing_published(
                            conn, internal_listing_id, final_state="active")
                    except Exception as exc:  # noqa: BLE001 - Etsy už je active
                        emit("etsy_api", logging.ERROR,
                             "⚠️ Listing je aktivní na Etsy, ale lokální "
                             f"evidence publikace selhala: {exc}")
                        _record_pending_sync(
                            "activate_listing_evidence",
                            {"etsy_listing_id": listing_id,
                             "internal_listing_id": internal_listing_id,
                             "expected": "metadata i DB active, "
                                         "schválení publikace spotřebované"},
                            exc)
                return True
            emit("etsy_api", logging.ERROR, f"❌ Chyba při změně stavu listingu: {response.status_code} - {response.text}")
            return False
        except (EtsyAuthError, requests.RequestException) as e:
            emit("etsy_api", logging.ERROR, f"❌ Chyba při změně stavu listingu: {e}")
            return False
        finally:
            if conn is not None:
                conn.close()

    # Pole, která smí běžná úprava listingu měnit přes API (bod 59).
    # Stav listingu se mění výhradně přes update_listing_state a
    # publikace navíc prochází bránou manager/publication.py (bod 57).
    UPDATABLE_LISTING_FIELDS = (
        "title", "description", "tags", "price", "quantity", "who_made",
        "when_made", "taxonomy_id", "shop_section_id", "is_digital",
        "materials", "should_auto_renew",
    )

    def update_listing(self, listing_id: str, data: Dict[str, Any]) -> bool:
        """Upraví pole existujícího listingu přes oficiální API (bod 59).

        Nahrazuje Selenium cestu pro úpravu názvu, popisu, tagů, ceny a
        kategorie. Nepovolená pole (např. state) odmítne, aby se stav
        neměnil mimo update_listing_state a publikační bránu.
        """
        unknown = sorted(set(data) - set(self.UPDATABLE_LISTING_FIELDS))
        if unknown:
            emit("etsy_api", logging.ERROR,
                 f"❌ update_listing odmítl nepovolená pole: {', '.join(unknown)}")
            return False
        if not data:
            return False
        # Brána změny ceny: evidovaný listing smí cenu změnit jen
        # podle schváleného návrhu přesné ceny.
        conn = internal_listing_id = price_approval_id = None
        if "price" not in data:
            # Necenová úprava: jen fail-closed kontrola DB (bod 95).
            try:
                check_conn, *_ = _manager_lookup(etsy_listing_id=listing_id)
            except Exception as exc:  # noqa: BLE001 - fail closed
                _gate_blocked("Úprava listingu",
                              f"databázi řídicí vrstvy nelze přečíst ({exc})")
                return False
            if check_conn is not None:
                check_conn.close()
        if "price" in data:
            try:
                conn, internal_listing_id, _pid, _iid, _psku = _manager_lookup(
                    etsy_listing_id=listing_id)
            except Exception as exc:  # noqa: BLE001 - fail closed
                _gate_blocked("Změna ceny",
                              f"databázi řídicí vrstvy nelze přečíst ({exc})")
                return False
            if conn is not None and internal_listing_id is not None:
                row = conn.execute(
                    "SELECT price FROM listings WHERE id = ?",
                    (internal_listing_id,)).fetchone()
                current = row[0] if row else None
                try:
                    new_price = float(data["price"])
                except (TypeError, ValueError):
                    conn.close()
                    _gate_blocked("Změna ceny", "nová cena není číslo")
                    return False
                if current is None or abs(new_price - float(current)) > 1e-9:
                    from manager import audit, pricing
                    for candidate in conn.execute(
                            "SELECT id FROM approvals WHERE "
                            "approval_type = 'price_change' AND "
                            "entity_type = 'listings' AND entity_id = ? "
                            "ORDER BY id", (internal_listing_id,)):
                        approval_id = audit.available_approval(
                            conn, approval_type="price_change",
                            entity_type="listings",
                            entity_id=internal_listing_id,
                            approval_id=candidate[0])
                        if approval_id is None:
                            continue
                        row_a = conn.execute(
                            "SELECT * FROM approvals WHERE id = ?",
                            (approval_id,)).fetchone()
                        try:
                            proposal = pricing._load_price_proposal(conn, row_a)
                            if abs(float(proposal["new_price"]) - new_price) < 1e-9:
                                price_approval_id = approval_id
                                break
                        except Exception:  # noqa: BLE001 - neplatný návrh
                            continue
                    if price_approval_id is None:
                        conn.close()
                        _gate_blocked(
                            "Změna ceny",
                            "chybí platné schválení majitele pro přesně "
                            f"cenu {new_price} (brána price_change)")
                        return False
            elif conn is not None:
                emit("etsy_api", logging.WARNING,
                     f"⚠️ Změna ceny listingu {listing_id}: listing není "
                     "v evidenci řídicí vrstvy, brána se neuplatní.")
        url = f"{self.BASE_URL}/application/shops/{self.shop_id}/listings/{listing_id}"
        try:
            response = self._request("PATCH", url, data=data)
            if response.status_code == 200:
                emit("etsy_api", logging.INFO, f"✅ Listing {listing_id} upraven přes API.")
                if price_approval_id is not None and conn is not None:
                    try:
                        from manager import pricing
                        pricing.apply_price_change(
                            conn, listing_id=internal_listing_id,
                            approval_id=price_approval_id)
                    except Exception as exc:  # noqa: BLE001 - Etsy už změněno
                        emit("etsy_api", logging.ERROR,
                             "⚠️ Cena je změněná na Etsy, ale lokální "
                             f"evidence změny selhala: {exc}")
                        _record_pending_sync(
                            "price_change_evidence",
                            {"etsy_listing_id": listing_id,
                             "internal_listing_id": internal_listing_id,
                             "approval_id": price_approval_id,
                             "new_price": data.get("price"),
                             "expected": "evidence ceny a spotřebované "
                                         "schválení price_change"},
                            exc)
                return True
            emit("etsy_api", logging.ERROR, f"❌ Chyba při úpravě listingu: {response.status_code} - {response.text}")
            return False
        except (EtsyAuthError, requests.RequestException) as e:
            emit("etsy_api", logging.ERROR, f"❌ Chyba při úpravě listingu: {e}")
            return False
        finally:
            if conn is not None:
                conn.close()

    def get_listing(self, listing_id: str) -> Optional[Dict[Any, Any]]:
        """Vrátí detail listingu (stav, soubory, obrázky) nebo None."""
        url = f"{self.BASE_URL}/application/listings/{listing_id}"
        try:
            response = self._request("GET", url, params={"includes": "Images"})
            if response.status_code == 200:
                return response.json()
            emit("etsy_api", logging.ERROR, f"❌ Chyba při načtení listingu: {response.status_code} - {response.text}")
            return None
        except (EtsyAuthError, requests.RequestException) as e:
            emit("etsy_api", logging.ERROR, f"❌ Chyba při načtení listingu: {e}")
            return None

    def get_shop_listings(self, state: str = "active", limit: int = 50, offset: int = 0) -> Optional[list]:
        """Vrátí seznam listingů obchodu daného stavu ('active', 'draft', ...) (None při chybě).

        Args:
            state: Stav listingů ('active', 'draft', 'inactive', 'sold_out')
            limit: Počet listingů na stránku (max 100 dle Etsy API)
            offset: Posun stránkování
        """
        url = f"{self.BASE_URL}/application/shops/{self.shop_id}/listings"
        try:
            response = self._request("GET", url, params={"state": state, "limit": limit, "offset": offset})
            if response.status_code == 200:
                return response.json().get("results", [])
            emit("etsy_api", logging.ERROR, f"❌ Chyba při načtení seznamu listingů: {response.status_code} - {response.text}")
            return None
        except (EtsyAuthError, requests.RequestException) as e:
            emit("etsy_api", logging.ERROR, f"❌ Chyba při načtení seznamu listingů: {e}")
            return None

    def delete_draft_listing(self, listing_id: str) -> bool:
        """Smaže draft listing (aktivní listingy smazat nelze, ty lze jen převést na draft).

        Evidovaný listing/produkt vyžaduje schválení mazání majitelem;
        po úspěchu se schválení spotřebuje. Neevidovaný projde
        s varováním.
        """
        conn = internal_listing_id = product_id = approval_id = None
        entity_type = entity_id = None
        try:
            conn, internal_listing_id, product_id, _iid, _psku = _manager_lookup(
                etsy_listing_id=listing_id)
        except Exception as exc:  # noqa: BLE001 - fail closed
            _gate_blocked("Smazání draftu",
                          f"databázi řídicí vrstvy nelze přečíst ({exc})")
            return False
        if conn is not None and internal_listing_id is not None:
            from manager import audit
            for entity_type, entity_id in (
                    ("listings", internal_listing_id),
                    ("products", product_id)):
                approval_id = audit.available_approval(
                    conn, approval_type="deletion",
                    entity_type=entity_type, entity_id=entity_id)
                if approval_id is not None:
                    break
            if approval_id is None:
                conn.close()
                _gate_blocked(
                    "Smazání draftu",
                    "chybí platné schválení mazání majitelem "
                    "(brána deletion)")
                return False
        elif conn is not None:
            emit("etsy_api", logging.WARNING,
                 f"⚠️ Smazání draftu {listing_id}: listing není "
                 "v evidenci řídicí vrstvy, brána se neuplatní.")
        url = f"{self.BASE_URL}/application/shops/{self.shop_id}/listings/{listing_id}"
        try:
            response = self._request("DELETE", url)
            if response.status_code == 204:
                emit("etsy_api", logging.INFO, f"✅ Draft listing {listing_id} smazán.")
                if approval_id is not None and conn is not None:
                    try:
                        from manager import audit
                        audit.consume_approval(
                            conn, approval_id, actor="owner",
                            entity_type=entity_type, entity_id=entity_id,
                            field="deleted", old_value=str(listing_id),
                            reason="Draft listing smazán přes Etsy API "
                                   "po schválení majitele.")
                    except Exception as exc:  # noqa: BLE001 - Etsy už smazáno
                        emit("etsy_api", logging.ERROR,
                             "⚠️ Draft je smazaný na Etsy, ale lokální "
                             f"evidence mazání selhala: {exc}")
                        _record_pending_sync(
                            "delete_draft_evidence",
                            {"etsy_listing_id": listing_id,
                             "internal_listing_id": internal_listing_id,
                             "approval_id": approval_id,
                             "entity_type": entity_type,
                             "entity_id": entity_id,
                             "expected": "evidence mazání a spotřebované "
                                         "schválení deletion"},
                            exc)
                return True
            emit("etsy_api", logging.ERROR, f"❌ Chyba při mazání draftu: {response.status_code} - {response.text}")
            return False
        except (EtsyAuthError, requests.RequestException) as e:
            emit("etsy_api", logging.ERROR, f"❌ Chyba při mazání draftu: {e}")
            return False
        finally:
            if conn is not None:
                conn.close()

    def get_taxonomy_nodes(self) -> list:
        """Vrátí strom kategorií prodejce (seller taxonomy); výsledek se cachuje."""
        if self._taxonomy_cache is not None:
            return self._taxonomy_cache
        url = f"{self.BASE_URL}/application/seller-taxonomy/nodes"
        try:
            response = self._request("GET", url)
            if response.status_code == 200:
                self._taxonomy_cache = response.json().get("results", [])
                return self._taxonomy_cache
            emit("etsy_api", logging.ERROR, f"❌ Chyba při načtení taxonomie: {response.status_code} - {response.text}")
        except (EtsyAuthError, requests.RequestException) as e:
            emit("etsy_api", logging.ERROR, f"❌ Chyba při načtení taxonomie: {e}")
        return []

    def find_taxonomy_id(self, path: list) -> Optional[int]:
        """Najde ID kategorie podle cesty názvů, např. ['Art & Collectibles', 'Prints', 'Digital Prints']."""
        nodes = self.get_taxonomy_nodes()
        node = None
        for name in path:
            node = next((n for n in nodes if str(n.get("name", "")).lower() == name.lower()), None)
            if node is None:
                return None
            nodes = node.get("children") or []
        return node.get("id") if node else None


if __name__ == "__main__":
    from dotenv import load_dotenv

    load_dotenv(PROJECT_ROOT / ".env")

    try:
        client = EtsyClient.from_env()
    except EtsyAuthError as e:
        emit("etsy_api", logging.ERROR, f"❌ {e}")
        raise SystemExit(1)

    emit("etsy_api", logging.INFO, "Provádím test spojení s Etsy...")
    info = client.get_shop_info()
    if info:
        emit("etsy_api", logging.INFO, f"Spojení úspěšné! Obchod: {info.get('shop_name')}")
    else:
        emit("etsy_api", logging.ERROR, "Spojení selhalo.")
        raise SystemExit(1)
