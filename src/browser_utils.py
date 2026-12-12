"""Browser utilities pro Selenium fallback uploader (bod 13/60).

Bez stealth úprav: žádná stealth knihovna, žádný přepis user agenta,
žádné napodobování lidského chování. Fallback se neskrývá před Etsy.
"""

import os
import time
from pathlib import Path
from typing import Optional

from selenium import webdriver
from selenium.webdriver.chrome.options import Options
from selenium.webdriver.chrome.service import Service
from selenium.webdriver.common.by import By
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.remote.webelement import WebElement
from selenium.common.exceptions import TimeoutException, WebDriverException
from webdriver_manager.chrome import ChromeDriverManager

from src.logger import setup_logger

logger = setup_logger("browser_utils")


def _fix_driver_path(path: str) -> str:
    """Opraví cestu od webdriver-manageru.

    Verze 4.0.1 u balíčků Chrome for Testing někdy vrátí první soubor z archivu
    (např. THIRD_PARTY_NOTICES.chromedriver) místo samotného programu `chromedriver`.
    """
    p = Path(path)
    if p.name in ("chromedriver", "chromedriver.exe"):
        return path
    for candidate in (p.parent / "chromedriver", p.parent / "chromedriver.exe"):
        if candidate.is_file():
            if os.name == "posix":
                candidate.chmod(candidate.stat().st_mode | 0o111)
            return str(candidate)
    return path


def create_driver(headless: bool = False) -> webdriver.Chrome:
    """Vytvoří Chrome WebDriver bez stealth úprav (fallback, bod 60).
    
    Args:
        headless: Run browser in headless mode
        
    Returns:
        Configured Chrome WebDriver instance
    """
    options = Options()
    
    if headless:
        options.add_argument("--headless=new")
    
    # Základní volby prohlížeče (bez skrývání automatizace)
    options.add_argument("--no-sandbox")
    options.add_argument("--disable-dev-shm-usage")
    options.add_argument("--disable-extensions")
    options.add_argument("--disable-gpu")
    
    # Window size
    options.add_argument("--window-size=1920,1080")
    
    # Primárně Selenium Manager (součást Selenium, vybere ovladač podle nainstalovaného Chromu),
    # záložně webdriver-manager s opravenou cestou k ovladači.
    try:
        driver = webdriver.Chrome(options=options)
    except (WebDriverException, OSError) as exc:
        logger.warning(f"Selenium Manager selhal ({exc}), zkouším webdriver-manager")
        service = Service(_fix_driver_path(ChromeDriverManager().install()))
        driver = webdriver.Chrome(service=service, options=options)
    
    logger.info("Chrome driver created successfully (fallback, bez stealth)")
    return driver


def polite_delay(min_seconds: float = 2, max_seconds: float = 10) -> None:
    """Pevná zdvořilostní pauza mezi kroky.

    Náhodné napodobování člověka je zakázané (bod 60); čeká se jen
    dolní mez, aby se server nezahltil.
    """
    time.sleep(max(0.0, min_seconds))


def scroll_page(driver, direction: str = "down", steps: int = 3) -> None:
    """Obyčejné posunutí stránky o pevný krok (bez napodobování člověka)."""
    amount = 400 if direction == "down" else -400
    for _ in range(steps):
        driver.execute_script(f"window.scrollBy(0, {amount});")



def wait_for_element(
    driver,
    selector: str,
    by: By = By.CSS_SELECTOR,
    timeout: int = 10,
    clickable: bool = False
) -> Optional[WebElement]:
    """Wait for element to be present or clickable.
    
    Args:
        driver: Selenium WebDriver instance
        selector: Element selector
        by: Selector type (CSS, XPATH, etc.)
        timeout: Wait timeout in seconds
        clickable: Wait for element to be clickable
        
    Returns:
        Nalezený WebElement nebo None, pokud se element do timeoutu neobjevil
    """
    wait = WebDriverWait(driver, timeout)
    
    try:
        if clickable:
            return wait.until(EC.element_to_be_clickable((by, selector)))
        return wait.until(EC.presence_of_element_located((by, selector)))
    except (TimeoutException, WebDriverException) as e:
        logger.error(f"Element not found: {selector} - {e}")
        return None


def safe_click(driver, element, retry_count: int = 3) -> bool:
    """Click element with retry logic.
    
    Args:
        driver: Selenium WebDriver instance
        element: Element to click
        retry_count: Number of retry attempts
        
    Returns:
        True if click successful, False otherwise
    """
    for attempt in range(retry_count):
        try:
            # Try regular click first
            element.click()
            return True
        except Exception as e:
            logger.warning(f"Click attempt {attempt + 1} failed: {e}")
            # Try JavaScript click as fallback
            try:
                driver.execute_script("arguments[0].click();", element)
                return True
            except Exception as js_e:
                logger.error(f"JavaScript click failed: {js_e}")
                polite_delay(1, 2)
    
    return False


def upload_file(driver, file_input_selector: str, file_path: str) -> bool:
    """Upload file using file input.
    
    Args:
        driver: Selenium WebDriver instance
        file_input_selector: CSS selector for file input
        file_path: Path to file to upload
        
    Returns:
        True if upload successful, False otherwise
    """
    try:
        file_input = driver.find_element(By.CSS_SELECTOR, file_input_selector)
        file_input.send_keys(file_path)
        logger.info(f"File uploaded: {file_path}")
        return True
    except Exception as e:
        logger.error(f"File upload failed: {e}")
        return False


def find_element_by_any_selector(driver, selectors: list) -> Optional[webdriver.remote.webelement.WebElement]:
    """Najde element pomocí libovolného ze zadaných selektorů.
    
    Args:
        driver: Selenium WebDriver
        selectors: Seznam CSS selektorů
        
    Returns:
        Nalezený element nebo None
    """
    for selector in selectors:
        try:
            element = driver.find_element(By.CSS_SELECTOR, selector)
            if element and element.is_displayed():
                return element
        except WebDriverException:
            continue
    return None
