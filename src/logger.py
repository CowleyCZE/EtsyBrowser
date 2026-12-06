"""Logger module for Etsy Browser Bulk Uploader."""

import logging
import sys
from logging.handlers import TimedRotatingFileHandler
from datetime import datetime
from pathlib import Path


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


def log_error_screenshot(driver, error_name: str, log_dir: str = "logs") -> str:
    """Save error screenshot.

    Args:
        driver: Selenium WebDriver instance
        error_name: Name for the error/screenshot
        log_dir: Directory for screenshots

    Returns:
        Path to saved screenshot
    """
    log_path = Path(log_dir)
    log_path.mkdir(exist_ok=True)

    timestamp = datetime.now().strftime('%Y%m%d_%H%M%S')
    screenshot_name = f"error_{error_name}_{timestamp}.png"
    screenshot_path = log_path / screenshot_name

    try:
        driver.save_screenshot(str(screenshot_path))
        return str(screenshot_path)
    except Exception as e:
        logging.error(f"Failed to save screenshot: {e}")
        return ""
