"""Logger module for Etsy Browser Bulk Uploader."""

import logging
import sys
import time
from logging.handlers import TimedRotatingFileHandler
from datetime import datetime
from pathlib import Path

from src.path_safety import resolve_inside_root, sanitize_filename_component

# Retence screenshotů chyb (bod 99): mohou zachytit osobní údaje,
# proto se mažou po 14 dnech a drží se nejvýš 50 nejnovějších.
SCREENSHOT_RETENTION_DAYS = 14
SCREENSHOT_MAX_FILES = 50


class CurrentStdoutHandler(logging.StreamHandler):
    """Handler píšící do aktuálního sys.stdout.

    Stream se řeší až při zápisu, takže výstup zachytí i nahrazování sys.stdout:
    zachytávání výstupu úloh v GUI (src/jobs.py) a capsys v testech.
    """

    def __init__(self, level: int = logging.INFO) -> None:
        super().__init__(stream=sys.stdout)
        self.setLevel(level)

    def emit(self, record: logging.LogRecord) -> None:
        self.stream = sys.stdout
        super().emit(record)


def setup_logger(name: str = "etsy_uploader", log_dir: str = "logs") -> logging.Logger:
    """Set up logger with daily rotating file and console handlers.

    Args:
        name: Logger name
        log_dir: Directory for log files

    Returns:
        Configured logger instance
    """
    # Create logs directory if it doesn't exist
    log_path = Path(log_dir)
    log_path.mkdir(exist_ok=True)

    # Create logger
    logger = logging.getLogger(name)
    logger.setLevel(logging.DEBUG)

    # Avoid duplicate handlers
    if logger.handlers:
        return logger

    # File handler - one log file per day (rotated at midnight), instead
    # of a separate file for every run of every module
    file_handler = TimedRotatingFileHandler(
        log_path / "etsy_uploader.log", when="midnight", backupCount=14, encoding="utf-8"
    )
    file_handler.setLevel(logging.DEBUG)
    file_format = logging.Formatter(
        '%(asctime)s - %(name)s - %(levelname)s - %(message)s'
    )
    file_handler.setFormatter(file_format)

    # Console handler - info level (do aktuálního sys.stdout, viz CurrentStdoutHandler)
    console_handler = CurrentStdoutHandler()
    console_format = logging.Formatter('%(levelname)s: %(message)s')
    console_handler.setFormatter(console_format)

    logger.addHandler(file_handler)
    logger.addHandler(console_handler)

    return logger


def emit(logger_name: str, level: int, message: str, log_dir: str | None = None) -> None:
    """Zaloguje zprávu; handlery nastaví až při prvním použití (import zůstává bez vedlejších efektů).

    Bez `log_dir` se log píše do `logs/` v kořeni projektu (nezáleží na pracovním adresáři).
    """
    logger = logging.getLogger(logger_name)
    if not logger.handlers:
        project_root = Path(__file__).resolve().parent.parent
        setup_logger(logger_name, log_dir=str(log_dir or project_root / "logs"))
    logger.log(level, message)


def _prune_error_screenshots(log_path: Path) -> None:
    """Retence screenshotů chyb: max. stáří i počet (bod 99)."""
    try:
        shots = sorted(
            (f for f in log_path.glob("error_*.png") if f.is_file()),
            key=lambda f: f.stat().st_mtime, reverse=True)
    except OSError:
        return
    cutoff = time.time() - SCREENSHOT_RETENTION_DAYS * 86400
    for index, shot in enumerate(shots):
        try:
            if index >= SCREENSHOT_MAX_FILES or shot.stat().st_mtime < cutoff:
                shot.unlink()
        except OSError:
            pass


def log_error_screenshot(driver, error_name: str, log_dir: str = "logs") -> str:
    """Uloží screenshot chyby se sanitizovaným názvem a retencí (bod 99).

    error_name (často titulek produktu) se sanitizuje, takže z něj
    nejde uniknout z log složky; cesta se navíc ověří helperem
    „uvnitř kořene“. Screenshoty se neexportují do cloudu
    (denylist v manager/cloud_backup.py).
    """
    log_path = Path(log_dir)
    log_path.mkdir(parents=True, exist_ok=True)
    _prune_error_screenshots(log_path)

    timestamp = datetime.now().strftime('%Y%m%d_%H%M%S')
    safe_name = sanitize_filename_component(error_name, fallback="chyba")
    screenshot_name = f"error_{safe_name}_{timestamp}.png"
    try:
        screenshot_path = resolve_inside_root(log_path, screenshot_name)
    except ValueError as e:
        logging.error(f"Neplatný název screenshotu: {e}")
        return ""

    try:
        driver.save_screenshot(str(screenshot_path))
        return str(screenshot_path)
    except Exception as e:
        logging.error(f"Failed to save screenshot: {e}")
        return ""
