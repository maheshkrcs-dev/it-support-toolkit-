"""
Universal HP Warranty Extractor — In-Store Assets edition
Supports CSV, XLSX and XLSM inventory files.

Workflow:
  * Reads the existing Model and Configuration values from the inventory file.
  * Detects a serial-number column wherever it appears (including "Serial Number").
  * Uses HP's Multiple products form in batches of 2.
  * Reads warranty status from each matching result card.
  * Opens View details to read the actual End date.
  * Uses Multiple products mode first, in batches of 2.
  * If a serial is unresolved, uses Single product mode for that serial on Attempt 2.
  * The next batch always returns to Multiple products mode (2 serials).
  * Adds Model No, Laptop Warranty and Warranty Status without changing inventory columns.
  * Saves a separate output file after every completed batch and never overwrites input.

Install:
    py -m pip install --upgrade selenium pandas openpyxl

Before running:
    Set INPUT_FILE below to your inventory filename.
"""

from __future__ import annotations

import calendar
import logging
import re
import sys
import time
from datetime import date, datetime
from pathlib import Path

import pandas as pd
from selenium import webdriver
from selenium.common.exceptions import (
    ElementClickInterceptedException,
    NoSuchElementException,
    StaleElementReferenceException,
    TimeoutException,
    WebDriverException,
)
from selenium.webdriver.common.by import By
from selenium.webdriver.common.keys import Keys
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.support.ui import WebDriverWait


# ======================== USER SETTINGS ========================
INPUT_FILE = "inventory.csv"  # Replace with your inventory filename, or keep one CSV beside this script.
EXCEL_SHEET_NAME = None        # None = first worksheet
RESULT_TIMEOUT = 10
MAX_ATTEMPTS = 2
BATCH_SIZE = 2
REFRESH_MODEL_FROM_HP = True  # Look up serials even when Model No already has a value.
COUNTRY_NAME = "India"
FIELD_TIMEOUT = 25
PAGE_LOAD_TIMEOUT = 45
# ===============================================================

HP_URL = "https://support.hp.com/in-en/check-warranty"
MODEL_COLUMN = "Model No"
EXPIRY_COLUMN = "Laptop Warranty"
STATUS_COLUMN = "Warranty Status"
REMAINING_COLUMN = "Warranty Remaining days"
LEGACY_EXPIRY_COLUMNS = ("Warranty End Date", "Warranty expire date")
LEGACY_STATUS_COLUMNS = ("Warranty status",)
MONITOR_SERIAL_WORDS = ("monitor", "display", "screen")

BASE_DIR = Path(__file__).resolve().parent
INPUT_PATH = BASE_DIR / INPUT_FILE
OUTPUT_SUFFIX = ".xlsx" if INPUT_PATH.suffix.lower() == ".xlsm" else INPUT_PATH.suffix
OUTPUT_PATH = INPUT_PATH.with_name(f"{INPUT_PATH.stem}_Warranty{OUTPUT_SUFFIX}")
LOG_PATH = OUTPUT_PATH.with_suffix(".log")

SERIAL_HEADER_ALIASES = {
    "laptop serial no", "laptop serial number", "laptop serial",
    "laptop sr no", "laptop sr. no", "laptop s/n",
    "serial number", "serial no", "asset serial no", "asset serial number",
    "asset serial", "serial", "serialnumber", "serial #", "asset serial no.",
    "asset serial #", "hp serial number", "product serial number",
    "device serial number", "service tag", "device serial",
}

SERVER_UNAVAILABLE_PHRASES = (
    "server is not available", "server not available", "service unavailable",
    "temporarily unavailable", "site is temporarily unavailable", "too many requests",
)

NO_RESULT_PHRASES = (
    "no results found", "no result found", "could not find your product",
    "product not found", "serial number was not found", "we couldn't find",
    "we could not find", "unable to find your product",
)

STATUS_MAP = {
    "active": "Active",
    "expired": "Expired",
    "inactive": "Expired",
    "out of warranty": "Expired",
    "not covered": "Expired",
    "coverage ended": "Expired",
    "cancelled": "Expired",
    "canceled": "Expired",
}


class HPServerUnavailable(RuntimeError):
    """HP returned a temporary service error; retry after a cooldown."""


def hp_server_unavailable(text: str) -> bool:
    lowered = (text or "").lower()
    return any(phrase in lowered for phrase in SERVER_UNAVAILABLE_PHRASES)


def raise_if_hp_unavailable(driver):
    body = driver.find_element(By.TAG_NAME, "body").text or ""
    if hp_server_unavailable(body):
        raise HPServerUnavailable("HP warranty site reports that the server is unavailable.")


def normalize_header(value: object) -> str:
    text = str(value).replace("\ufeff", "").strip().lower()
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9]+", " ", text)).strip()


def load_input(path: Path):
    suffix = path.suffix.lower()
    if suffix == ".csv":
        try:
            df = pd.read_csv(path, dtype=str, keep_default_na=False, encoding="utf-8-sig")
        except UnicodeDecodeError:
            df = pd.read_csv(path, dtype=str, keep_default_na=False, encoding="cp1252")
        return df, "csv"
    if suffix in (".xlsx", ".xlsm"):
        df = pd.read_excel(
            path, sheet_name=EXCEL_SHEET_NAME if EXCEL_SHEET_NAME else 0,
            dtype=str, keep_default_na=False, engine="openpyxl"
        )
        return df, "excel"
    raise ValueError("Unsupported file type. Use .csv, .xlsx, or .xlsm.")


def save_output(df: pd.DataFrame, path: Path, file_type: str):
    if file_type == "csv":
        df.to_csv(path, index=False, encoding="utf-8-sig")
    else:
        df.to_excel(path, index=False, engine="openpyxl")


def find_laptop_serial_column(df: pd.DataFrame) -> str:
    """Find only the laptop serial column; never use Monitor Serial No."""
    normalized = [(column, normalize_header(column)) for column in df.columns]

    # Explicit laptop serial header wins.
    for column, name in normalized:
        if "laptop" in name and "serial" in name:
            return column

    aliases = {normalize_header(x) for x in SERIAL_HEADER_ALIASES}
    for column, name in normalized:
        if any(word in name for word in MONITOR_SERIAL_WORDS):
            continue
        if name in aliases:
            return column

    for column, name in normalized:
        if any(word in name for word in MONITOR_SERIAL_WORDS):
            continue
        if "serial" in name and any(
            word in name for word in ("asset", "device", "product", "hp", "laptop")
        ):
            return column

    raise ValueError(
        f"Cannot identify a LAPTOP serial-number column. Headers found: {list(df.columns)}. "
        "Monitor Serial No is explicitly excluded."
    )


def create_driver():
    options = webdriver.ChromeOptions()
    options.add_argument("--start-maximized")
    options.add_argument("--disable-notifications")
    options.add_argument("--disable-popup-blocking")
    options.add_argument("--lang=en-US")
    driver = webdriver.Chrome(options=options)
    driver.set_page_load_timeout(PAGE_LOAD_TIMEOUT)
    return driver


def visible_text(element) -> str:
    try:
        return (element.text or "").strip()
    except StaleElementReferenceException:
        return ""


def click_text(driver, text, timeout=FIELD_TIMEOUT):
    """Click a visible control even when HP implements its tabs as div/span elements."""
    needle = text.strip().lower()
    xpath = (
        "//*[self::button or self::a or @role='tab' or @role='button' "
        "or self::div or self::span or self::label]"
        "[translate(normalize-space(.),"
        "'ABCDEFGHIJKLMNOPQRSTUVWXYZ','abcdefghijklmnopqrstuvwxyz')="
        f"'{needle}']"
    )
    deadline = time.time() + timeout
    last_error = None
    while time.time() < deadline:
        candidates = driver.find_elements(By.XPATH, xpath)
        # Prefer the nearest explicitly interactive ancestor, otherwise click the exact text node's element.
        for candidate in candidates:
            try:
                if not candidate.is_displayed():
                    continue
                target = candidate
                for ancestor_xpath in ("./ancestor-or-self::*[@role='tab' or @role='button' or self::button or self::a][1]",):
                    ancestors = candidate.find_elements(By.XPATH, ancestor_xpath)
                    if ancestors:
                        target = ancestors[0]
                driver.execute_script("arguments[0].scrollIntoView({block:'center'});", target)
                try:
                    target.click()
                except (ElementClickInterceptedException, WebDriverException):
                    driver.execute_script("arguments[0].click();", target)
                return target
            except (StaleElementReferenceException, WebDriverException) as exc:
                last_error = exc
        time.sleep(0.2)
    raise TimeoutException(f"Could not click visible HP control/text: {text}. {last_error or ''}")


def visible_serial_inputs(driver):
    """Return visible HP serial fields using the form's stable placeholder first."""
    selectors = [
        "input[placeholder*='HU265BM18V']",
        "input[placeholder*='Example']",
        "input[aria-label*='serial' i]",
        "input[name*='serial' i]",
        "input[id*='serial' i]",
    ]
    found = []
    seen = set()
    for selector in selectors:
        try:
            elements = driver.find_elements(By.CSS_SELECTOR, selector)
        except WebDriverException:
            continue
        for element in elements:
            try:
                if not element.is_displayed() or not element.is_enabled():
                    continue
                if (element.get_attribute("type") or "text").lower() not in ("text", "search", ""):
                    continue
                key = element.id
                if key not in seen:
                    seen.add(key)
                    found.append(element)
            except (StaleElementReferenceException, WebDriverException):
                continue
        # The known HP placeholder uniquely identifies the serial boxes. Prefer that selector.
        if found and selector == selectors[0]:
            return found
    if found:
        return found
    # Conservative fallback: text inputs in the visible form whose nearby label says Serial number.
    for element in driver.find_elements(By.CSS_SELECTOR, "form input[type='text'], [role='form'] input[type='text']"):
        try:
            if element.is_displayed() and element.is_enabled():
                parent_text = element.find_element(By.XPATH, "./ancestor::*[self::form or @role='form'][1]").text.lower()
                if "serial number" in parent_text:
                    found.append(element)
        except (StaleElementReferenceException, NoSuchElementException, WebDriverException):
            continue
    return found


def get_serial_fields(driver, required_count):
    deadline = time.time() + FIELD_TIMEOUT
    while time.time() < deadline:
        fields = visible_serial_inputs(driver)
        if len(fields) >= required_count:
            return fields
        time.sleep(0.25)
    return visible_serial_inputs(driver)


def open_multiple_products_form(driver):
    """Open HP's multiple-entry form and verify it by its actual input fields.

    Do not continue in Single product mode. If HP's tab cannot be selected,
    stop the batch instead of silently falling back to one-at-a-time lookups.
    """
    driver.get(HP_URL)
    WebDriverWait(driver, FIELD_TIMEOUT).until(
        lambda d: "multiple products" in (d.find_element(By.TAG_NAME, "body").text or "").lower()
        or "how many products" in (d.find_element(By.TAG_NAME, "body").text or "").lower()
    )

    # HP has changed the tab markup over time. Find the exact visible label,
    # then click the nearest interactive ancestor (or the label itself).
    click_script = r"""
        const wanted = 'multiple products';
        const visible = el => {
          const r = el.getBoundingClientRect();
          const s = window.getComputedStyle(el);
          return r.width > 0 && r.height > 0 && s.visibility !== 'hidden' && s.display !== 'none';
        };
        const all = Array.from(document.querySelectorAll('button,a,[role="tab"],[role="button"],div,span,label'));
        const matches = all.filter(el => visible(el) && (el.innerText || el.textContent || '').trim().toLowerCase() === wanted);
        if (!matches.length) return false;
        // Prefer explicitly interactive elements; otherwise click a clickable-looking parent.
        let target = matches.find(el => el.matches('button,a,[role="tab"],[role="button"]'));
        if (!target) {
          for (const el of matches) {
            let p = el;
            for (let i = 0; i < 5 && p; i++, p = p.parentElement) {
              if (p.matches('button,a,[role="tab"],[role="button"]') || p.onclick || getComputedStyle(p).cursor === 'pointer') {
                target = p; break;
              }
            }
            if (target) break;
          }
        }
        target = target || matches[matches.length - 1];
        target.scrollIntoView({block: 'center'});
        target.click();
        return true;
    """
    clicked = driver.execute_script(click_script)
    if not clicked:
        raise TimeoutException("Could not locate HP's Multiple products tab.")

    # A multiple-products form must expose at least two serial inputs. This
    # verification prevents typing into the single-product form by mistake.
    try:
        WebDriverWait(driver, FIELD_TIMEOUT).until(lambda d: len(visible_serial_inputs(d)) >= 2)
    except TimeoutException as exc:
        body = (driver.find_element(By.TAG_NAME, "body").text or "").lower()
        raise TimeoutException(
            "HP remained in Single product mode: the Multiple products form did not expose "
            "two serial-number fields. No serials were entered. Visible page text begins: "
            + body[:250]
        ) from exc

    if len(visible_serial_inputs(driver)) < 2:
        raise TimeoutException("HP did not switch to Multiple products mode.")


def ensure_fields(driver, count):
    """Verify that HP Multiple products mode has the requested number of fields.

    This version intentionally uses HP's two default serial fields only.
    We do not click Add item.
    """
    if count != 2:
        raise ValueError("This version is configured for exactly 2 serials per HP batch.")
    fields = get_serial_fields(driver, 2)
    if len(fields) < 2:
        raise TimeoutException("HP Multiple products form did not provide two serial-number fields.")
    return fields[:2]

def select_country_if_needed(driver):
    # Screenshot shows India is the default. Only change a country selector if it isn't India.
    selects = driver.find_elements(By.TAG_NAME, "select")
    for select in selects:
        try:
            if not select.is_displayed():
                continue
            current = (select.get_attribute("value") or "").strip().lower()
            text = (select.text or "").strip().lower()
            if "india" in current or text == "india" or "india" in text:
                continue
            options = select.find_elements(By.TAG_NAME, "option")
            india = next((o for o in options if o.text.strip().lower() == COUNTRY_NAME.lower()), None)
            if india:
                india.click()
        except (WebDriverException, StaleElementReferenceException):
            continue


def submit_batch(driver, serials):
    if not 1 <= len(serials) <= 2:
        raise ValueError(f"HP batch must contain 1 or 2 serials; got {len(serials)}.")
    open_multiple_products_form(driver)
    ensure_fields(driver, 2)
    for i, serial in enumerate(serials):
        # Re-query after every entry because HP may rerender the form and stale old elements.
        fields = get_serial_fields(driver, len(serials))
        if len(fields) < len(serials):
            raise TimeoutException(f"Serial field {i + 1} disappeared while filling the batch.")
        field = fields[i]
        driver.execute_script("arguments[0].scrollIntoView({block:'center'});", field)
        field.click()
        field.send_keys(Keys.CONTROL, "a")
        field.send_keys(serial)
        actual = (field.get_attribute("value") or "").strip()
        if actual.upper() != serial.upper():
            # One direct value-set fallback, dispatching the events HP's frontend expects.
            driver.execute_script("""
                const el=arguments[0], value=arguments[1];
                const setter=Object.getOwnPropertyDescriptor(HTMLInputElement.prototype,'value').set;
                setter.call(el, value);
                el.dispatchEvent(new Event('input',{bubbles:true}));
                el.dispatchEvent(new Event('change',{bubbles:true}));
            """, field, serial)
            actual = (field.get_attribute("value") or "").strip()
        if actual.upper() != serial.upper():
            raise TimeoutException(f"Could not enter serial {serial} into field {i + 1}.")

    select_country_if_needed(driver)
    click_text(driver, "Submit", timeout=FIELD_TIMEOUT)

    WebDriverWait(driver, RESULT_TIMEOUT).until(
        lambda d: "multiple results" in (d.find_element(By.TAG_NAME, "body").text or "").lower()
        or any(p in (d.find_element(By.TAG_NAME, "body").text or "").lower() for p in NO_RESULT_PHRASES)
        or hp_server_unavailable(d.find_element(By.TAG_NAME, "body").text or "")
    )
    raise_if_hp_unavailable(driver)
    time.sleep(0.3)


def normalize_serial(value: str) -> str:
    return re.sub(r"\s+", "", str(value or "")).upper()


def parse_status(card_text: str):
    # Read status from the result card only, avoiding unrelated page text.
    lines = [re.sub(r"\s+", " ", x).strip() for x in card_text.splitlines() if x.strip()]
    for line in lines:
        low = line.lower()
        if low in STATUS_MAP:
            return STATUS_MAP[low]
        for phrase, status in STATUS_MAP.items():
            if re.search(rf"\b{re.escape(phrase)}\b", low):
                return status
    return None


def find_result_card(driver, serial):
    target = normalize_serial(serial)
    # Locate View details controls, then choose the nearest ancestor whose text contains this serial.
    controls = driver.find_elements(
        By.XPATH,
        "//*[self::a or self::button or @role='button']"
        "[contains(translate(normalize-space(.),"
        "'ABCDEFGHIJKLMNOPQRSTUVWXYZ','abcdefghijklmnopqrstuvwxyz'),'view details')]"
    )
    for control in controls:
        try:
            ancestor = control.find_element(
                By.XPATH,
                "./ancestor::*[contains(translate(., 'ABCDEFGHIJKLMNOPQRSTUVWXYZ','abcdefghijklmnopqrstuvwxyz'),'serial:')][1]"
            )
            card_text = visible_text(ancestor)
            serial_match = re.search(r"\bSerial\s*:\s*([A-Z0-9-]+)", card_text, re.I)
            if serial_match and normalize_serial(serial_match.group(1)) == target:
                return control, card_text
        except (NoSuchElementException, StaleElementReferenceException):
            continue

    # Fallback: locate an element with exact serial text and climb until a View details control is present.
    serial_nodes = driver.find_elements(
        By.XPATH, f"//*[contains(normalize-space(.), '{serial}')]"
    )
    for node in serial_nodes:
        try:
            for level in range(1, 8):
                ancestor = node.find_element(By.XPATH, f"./ancestor::*[{level}]")
                links = ancestor.find_elements(
                    By.XPATH,
                    ".//*[self::a or self::button or @role='button']"
                    "[contains(translate(normalize-space(.),"
                    "'ABCDEFGHIJKLMNOPQRSTUVWXYZ','abcdefghijklmnopqrstuvwxyz'),'view details')]"
                )
                if links and normalize_serial(serial) in normalize_serial(visible_text(ancestor)):
                    return links[0], visible_text(ancestor)
        except (NoSuchElementException, StaleElementReferenceException):
            continue
    return None, None


def extract_end_date(text: str):
    lines = [re.sub(r"\s+", " ", line).strip() for line in text.splitlines() if line.strip()]
    patterns = [
        r"\b\d{4}-\d{1,2}-\d{1,2}\b",
        r"\b\d{1,2}[/-]\d{1,2}[/-]\d{2,4}\b",
        r"\b(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|Jul(?:y)?|Aug(?:ust)?|Sep(?:t(?:ember)?)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)\s+\d{1,2},?\s+\d{4}\b",
        r"\b\d{1,2}\s+(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|Jul(?:y)?|Aug(?:ust)?|Sep(?:t(?:ember)?)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)\s+\d{4}\b",
    ]
    for i, line in enumerate(lines):
        if re.fullmatch(r"end\s*date\s*:?", line, re.I):
            chunk = " ".join(lines[i + 1:i + 3])
            for pattern in patterns:
                m = re.search(pattern, chunk, re.I)
                if m:
                    return m.group(0)
        m_label = re.search(r"\bend\s*date\b\s*:?\s*(.{0,80})", line, re.I)
        if m_label:
            for pattern in patterns:
                m = re.search(pattern, m_label.group(1), re.I)
                if m:
                    return m.group(0)
    return None


def calculate_remaining_days(end_date_text: str | None, status: str | None = None):
    """Format remaining coverage as calendar months and days; expired coverage is 0."""
    if status and status.strip().lower() == "expired":
        return "0"
    if not end_date_text:
        return None
    formats = (
        "%B %d, %Y", "%b %d, %Y", "%d %B %Y", "%d %b %Y",
        "%Y-%m-%d", "%m/%d/%Y", "%d/%m/%Y", "%m-%d-%Y", "%d-%m-%Y",
    )
    end_date = None
    for fmt in formats:
        try:
            end_date = datetime.strptime(end_date_text.strip(), fmt).date()
            break
        except ValueError:
            continue
    if end_date is None:
        return None

    today = date.today()
    months = (end_date.year - today.year) * 12 + end_date.month - today.month
    anchor_day = min(today.day, calendar.monthrange(today.year + (today.month - 1 + months) // 12,
                                                    (today.month - 1 + months) % 12 + 1)[1])
    anchor_month_index = today.month - 1 + months
    anchor = date(today.year + anchor_month_index // 12, anchor_month_index % 12 + 1, anchor_day)
    if anchor > end_date:
        months -= 1
        anchor_month_index = today.month - 1 + months
        anchor_day = min(today.day, calendar.monthrange(today.year + anchor_month_index // 12,
                                                        anchor_month_index % 12 + 1)[1])
        anchor = date(today.year + anchor_month_index // 12, anchor_month_index % 12 + 1, anchor_day)
    days = max(0, (end_date - anchor).days)
    month_label = "month" if months == 1 else "months"
    day_label = "day" if days == 1 else "days"
    return f"{months} {month_label} and {days} {day_label}"


def extract_model(text: str):
    """Extract HP model/product name from the warranty result/detail page."""
    lines=[re.sub(r"\s+"," ",str(x)).strip(" :-\t") for x in text.splitlines() if str(x).strip()]
    patterns=[
        r"^\s*model\s*(?:number|no\.?|#)?\s*[:\-]\s*(.+)$",
        r"^\s*product\s*model\s*[:\-]\s*(.+)$",
        r"^\s*model\s*name\s*[:\-]\s*(.+)$",
        r"^\s*product\s*name\s*[:\-]\s*(.+)$",
    ]
    for line in lines:
        for pattern in patterns:
            m=re.match(pattern,line,re.I)
            if m:
                value=m.group(1).strip()
                if value and not re.search(r"\b(product\s*number|serial\s*number)\b",value,re.I):
                    return value
    for i,line in enumerate(lines):
        if re.fullmatch(r"(?:product\s*)?name\s*:?",line,re.I) and i+1<len(lines):
            if lines[i+1]:
                return lines[i+1]
    # HP's coverage page places the device model heading immediately before its serial.
    for i, line in enumerate(lines):
        nearby = " ".join(lines[i + 1:i + 4]).lower()
        if re.match(r"^HP\s+\S", line, re.I) and "serial" in nearby:
            return line
    for line in lines:
        if re.search(r"\bHP\s+(?:ProBook|EliteBook|ZBook|Pro\s+Notebook|Elite\s+Notebook|Victus|OMEN|ENVY|Pavilion)\b",line,re.I):
            if len(line)<=180 and not re.search(r"\bserial\s*[:#]?\b",line,re.I):
                return line
    return None


def read_detail_for_result(driver, serial):
    control, card_text = find_result_card(driver, serial)
    if control is None:
        log.warning("No matching result card for serial %s.", serial)
        return None, None, None

    status = parse_status(card_text)
    model = extract_model(card_text)
    old_handles = set(driver.window_handles)
    driver.execute_script("arguments[0].scrollIntoView({block:'center'});", control)
    control.click()

    # HP may open details in the same tab or a new tab.
    try:
        WebDriverWait(driver, RESULT_TIMEOUT).until(
            lambda d: len(d.window_handles) > len(old_handles)
            or "end date" in (d.find_element(By.TAG_NAME, "body").text or "").lower()
            or hp_server_unavailable(d.find_element(By.TAG_NAME, "body").text or "")
        )
    except TimeoutException:
        pass

    new_handles = [h for h in driver.window_handles if h not in old_handles]
    opened_new_tab = bool(new_handles)
    if opened_new_tab:
        driver.switch_to.window(new_handles[-1])
    raise_if_hp_unavailable(driver)

    try:
        WebDriverWait(driver, RESULT_TIMEOUT).until(
            lambda d: "end date" in (d.find_element(By.TAG_NAME, "body").text or "").lower()
        )
        detail_text = driver.find_element(By.TAG_NAME, "body").text or ""
        expiry = extract_end_date(detail_text)
        status = parse_status(detail_text) or status
        model = extract_model(detail_text) or model
    except TimeoutException:
        expiry = None

    if opened_new_tab:
        driver.close()
        driver.switch_to.window(list(old_handles)[0])
    else:
        driver.back()
        WebDriverWait(driver, RESULT_TIMEOUT).until(
            lambda d: "multiple results" in (d.find_element(By.TAG_NAME, "body").text or "").lower()
        )
    return expiry, status, model


def lookup_batch(driver, serials):
    submit_batch(driver, serials)
    page_text=(driver.find_element(By.TAG_NAME,"body").text or "").lower()
    if any(p in page_text for p in NO_RESULT_PHRASES):
        return {s: ("Not Found","Not Found","Not Found","Not Found") for s in serials}

    results={}
    for serial in serials:
        try:
            expiry,status,model=read_detail_for_result(driver,serial)
            if expiry or status or model:
                results[serial]=(expiry or "Not Found",status or "Not Found",model or "Not Found","Completed")
            else:
                results[serial]=(None,None,None,"Not Found")
        except HPServerUnavailable:
            raise
        except (TimeoutException,NoSuchElementException,StaleElementReferenceException,
                ElementClickInterceptedException,WebDriverException) as exc:
            log.warning("Could not extract details for %s: %s",serial,str(exc)[:180])
            try:
                if "multiple-results" not in driver.current_url.lower():
                    driver.back(); time.sleep(0.5)
            except WebDriverException:
                pass
            results[serial]=(None,None,None,"Not Found")
    return results


def lookup_single(driver, serial):
    last=(None,None,None,"Not Found")
    for attempt in range(1,MAX_ATTEMPTS+1):
        try:
            driver.get(HP_URL)
            try: click_text(driver,"Single product",timeout=5)
            except TimeoutException: pass
            fields=get_serial_fields(driver,1)
            if not fields: raise TimeoutException("No serial input found on single-product form.")
            fields[0].clear(); fields[0].send_keys(serial); fields[0].send_keys("\n")
            WebDriverWait(driver,RESULT_TIMEOUT).until(
                lambda d:"end date" in (d.find_element(By.TAG_NAME,"body").text or "").lower()
                or any(p in (d.find_element(By.TAG_NAME,"body").text or "").lower() for p in NO_RESULT_PHRASES)
                or hp_server_unavailable(d.find_element(By.TAG_NAME,"body").text or ""))
            text=driver.find_element(By.TAG_NAME,"body").text or ""
            if hp_server_unavailable(text):
                raise HPServerUnavailable("HP warranty site reports that the server is unavailable.")
            if any(p in text.lower() for p in NO_RESULT_PHRASES):
                last=("Not Found","Not Found","Not Found","Not Found")
            else:
                expiry=extract_end_date(text); status=parse_status(text); model=extract_model(text)
                if expiry or status or model:
                    return (expiry or "Not Found",status or "Not Found",model or "Not Found","Completed")
                last=("Not Found","Not Found","Not Found","Not Found")
        except (TimeoutException,NoSuchElementException,StaleElementReferenceException,
                ElementClickInterceptedException,WebDriverException) as exc:
            log.warning("Single retry %d/%d for %s failed: %s",attempt,MAX_ATTEMPTS,serial,str(exc)[:180])
    return last


def chunks(items, size):
    for start in range(0, len(items), size):
        yield items[start:start + size]


def validate_batch_size():
    """This version intentionally uses HP's two default serial fields."""
    if BATCH_SIZE != 2:
        raise ValueError("BATCH_SIZE must remain exactly 2 for this version.")


def main():
    validate_batch_size()
    global INPUT_PATH, OUTPUT_PATH, LOG_PATH
    if not INPUT_PATH.exists():
        candidates = sorted(p for p in BASE_DIR.glob("*.csv") if not p.stem.endswith("_Warranty"))
        if len(candidates) == 1:
            INPUT_PATH = candidates[0]
            OUTPUT_PATH = INPUT_PATH.with_name(f"{INPUT_PATH.stem}_Warranty{INPUT_PATH.suffix}")
            LOG_PATH = OUTPUT_PATH.with_suffix(".log")
    if not INPUT_PATH.exists():
        print(f"ERROR: Input file not found: {INPUT_PATH}")
        print("Edit INPUT_FILE at the top of the script.")
        sys.exit(1)

    try:
        resume_path = OUTPUT_PATH if OUTPUT_PATH.exists() else INPUT_PATH
        df, file_type = load_input(resume_path)
        serial_column = find_laptop_serial_column(df)
    except Exception as exc:
        print(f"ERROR: {exc}")
        sys.exit(1)

    # Preserve existing columns. Create only required missing output columns.
    if EXPIRY_COLUMN not in df.columns:
        for legacy in LEGACY_EXPIRY_COLUMNS:
            if legacy in df.columns:
                df.rename(columns={legacy: EXPIRY_COLUMN}, inplace=True)
                break
        else:
            df[EXPIRY_COLUMN]=""

    if STATUS_COLUMN not in df.columns:
        for legacy in LEGACY_STATUS_COLUMNS:
            if legacy in df.columns:
                df.rename(columns={legacy: STATUS_COLUMN}, inplace=True)
                break
        else:
            df[STATUS_COLUMN]=""

    if MODEL_COLUMN not in df.columns:
        df[MODEL_COLUMN]=""

    if REMAINING_COLUMN not in df.columns:
        df[REMAINING_COLUMN]=""

    log.info("Using LAPTOP serial column '%s'; monitor serial columns are ignored.", serial_column)


    save_output(df, OUTPUT_PATH, file_type)
    log.info("Input: %s", INPUT_PATH)
    if OUTPUT_PATH.exists():
        log.info("Resuming from existing output: %s", OUTPUT_PATH)
    log.info("Serial column: %s | rows: %d | batch size: %d", serial_column, len(df), BATCH_SIZE)
    log.info("Output columns: %s | %s | %s | %s", MODEL_COLUMN, EXPIRY_COLUMN, STATUS_COLUMN, REMAINING_COLUMN)
    log.info("Output: %s | RESULT_TIMEOUT=%d | MAX_ATTEMPTS=%d", OUTPUT_PATH, RESULT_TIMEOUT, MAX_ATTEMPTS)

    # Gather rows requiring a lookup; preserve row indices for safe mapping back.
    pending = []
    for idx in range(len(df)):
        serial = str(df.at[idx, serial_column]).strip()
        if not serial:
            continue
        values = (
            str(df.at[idx, EXPIRY_COLUMN]).strip(),
            str(df.at[idx, STATUS_COLUMN]).strip(),
            str(df.at[idx, MODEL_COLUMN]).strip(),
            str(df.at[idx, REMAINING_COLUMN]).strip(),
        )
        if all(value and value.lower() != "not found" for value in values):
            continue
        pending.append((idx, serial))

    # De-duplicate lookups but map each result back to every matching input row.
    serial_to_rows = {}
    for idx, serial in pending:
        serial_to_rows.setdefault(serial, []).append(idx)
    unique_serials = list(serial_to_rows.keys())

    driver = None
    completed = not_found = 0
    try:
        driver = create_driver()
        batches = list(chunks(unique_serials, BATCH_SIZE))  # 2 serials per HP submission; final batch is handled only if one serial remains
        for batch_no, batch in enumerate(batches, 1):
            log.info("Batch %d/%d: submitting %d serials.", batch_no, len(batches), len(batch))
            unresolved = list(batch)
            final_results = {}

            # Attempt 1 is ALWAYS the preferred Multiple products workflow (2 serials).
            # If a serial cannot be resolved from the multiple-results page, Attempt 2
            # switches ONLY that unresolved serial to Single product mode. The next batch
            # returns to Multiple products mode with its next pair.
            log.info("Attempt 1/%d: Multiple products mode for %d serial(s).", MAX_ATTEMPTS, len(unresolved))

            attempt_results = {}
            for sub_batch in chunks(unresolved, BATCH_SIZE):
                try:
                    attempt_results.update(lookup_batch(driver, sub_batch))
                except HPServerUnavailable:
                    raise
                except (TimeoutException, NoSuchElementException, StaleElementReferenceException,
                        ElementClickInterceptedException, WebDriverException) as exc:
                    log.warning("Multiple-products attempt failed: %s", str(exc)[:220])
                    for serial in sub_batch:
                        attempt_results.setdefault(serial, (None, None, None, "Not Found"))

            next_unresolved = []
            for serial in unresolved:
                expiry, status, model, outcome = attempt_results.get(
                    serial, (None, None, None, "Not Found")
                )
                previous_expiry, previous_status, previous_model = final_results.get(
                    serial, (None, None, None)
                )
                if expiry not in (None, "", "Not Found"):
                    previous_expiry = expiry
                if status not in (None, "", "Not Found"):
                    previous_status = status
                if model not in (None, "", "Not Found"):
                    previous_model = model
                final_results[serial] = (previous_expiry, previous_status, previous_model)

                if (
                    previous_expiry in (None, "", "Not Found")
                    or previous_status in (None, "", "Not Found")
                    or previous_model in (None, "", "Not Found")
                ):
                    next_unresolved.append(serial)

            # Attempt 2: Single product fallback for ONLY the unresolved serials.
            # This is intentionally one serial at a time. After this batch is finished,
            # the outer loop automatically returns to Multiple products mode for the next pair.
            unresolved = next_unresolved
            if unresolved and MAX_ATTEMPTS >= 2:
                log.info("Attempt 2/%d: %d unresolved serial(s) -> Single product fallback, one at a time.",
                         MAX_ATTEMPTS, len(unresolved))
                for serial in list(unresolved):
                    try:
                        expiry, status, model, outcome = lookup_single(driver, serial)
                    except (TimeoutException, NoSuchElementException, StaleElementReferenceException,
                            ElementClickInterceptedException, WebDriverException) as exc:
                        log.warning("Single-product fallback failed for %s: %s", serial, str(exc)[:220])
                        expiry, status, model = None, None, None

                    previous_expiry, previous_status, previous_model = final_results.get(
                        serial, (None, None, None)
                    )
                    if expiry not in (None, "", "Not Found"):
                        previous_expiry = expiry
                    if status not in (None, "", "Not Found"):
                        previous_status = status
                    if model not in (None, "", "Not Found"):
                        previous_model = model
                    final_results[serial] = (previous_expiry, previous_status, previous_model)

                # No third attempt. The next outer batch will start again in Multiple products mode.
                unresolved = []

            for serial in batch:
                expiry, status, model = final_results.get(serial, (None, None, None))
                expiry_found = expiry not in (None, "", "Not Found")
                status_found = status not in (None, "", "Not Found")
                model_found = model not in (None, "", "Not Found")

                if expiry_found and status_found and model_found:
                    completed += 1
                else:
                    not_found += 1

                for idx in serial_to_rows[serial]:
                    existing_expiry = str(df.at[idx, EXPIRY_COLUMN]).strip()
                    existing_status = str(df.at[idx, STATUS_COLUMN]).strip()
                    existing_model = str(df.at[idx, MODEL_COLUMN]).strip()
                    existing_remaining = str(df.at[idx, REMAINING_COLUMN]).strip()

                    if expiry_found:
                        df.at[idx, EXPIRY_COLUMN] = expiry
                    elif not existing_expiry:
                        df.at[idx, EXPIRY_COLUMN] = "Not Found"

                    if status_found:
                        df.at[idx, STATUS_COLUMN] = status
                    elif not existing_status:
                        df.at[idx, STATUS_COLUMN] = "Not Found"

                    if model_found:
                        df.at[idx, MODEL_COLUMN] = model
                    elif not existing_model:
                        df.at[idx, MODEL_COLUMN] = "Not Found"

                    effective_expiry = expiry if expiry_found else existing_expiry
                    effective_status = status if status_found else existing_status
                    remaining_days = calculate_remaining_days(effective_expiry, effective_status)
                    if remaining_days is not None:
                        df.at[idx, REMAINING_COLUMN] = str(remaining_days)
                    elif effective_status.strip().lower() == "expired":
                        df.at[idx, REMAINING_COLUMN] = "0"
                    elif not existing_remaining:
                        df.at[idx, REMAINING_COLUMN] = "Not Found"

            save_output(df, OUTPUT_PATH, file_type)
            log.info("Saved batch %d/%d. Completed=%d | Not Found=%d",
                     batch_no, len(batches), completed, not_found)

    except HPServerUnavailable as exc:
        log.error("HP remained unavailable after retries. Completed batches are saved; rerun later to resume. %s", exc)
    except KeyboardInterrupt:
        log.warning("Interrupted. Progress saved so far.")
    finally:
        try:
            save_output(df, OUTPUT_PATH, file_type)
        except Exception as exc:
            log.error("Final save failed: %s", exc)
        if driver is not None:
            try:
                driver.quit()
            except Exception:
                pass

    log.info("=" * 55)
    log.info("FINISHED")
    log.info("Output: %s", OUTPUT_PATH)
    log.info("Complete lookups: %d | Incomplete / Not Found lookups: %d", completed, not_found)
    log.info("Log: %s", LOG_PATH)


if __name__ == "__main__":
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s | %(levelname)s | %(message)s",
        handlers=[
            logging.FileHandler(LOG_PATH, encoding="utf-8"),
            logging.StreamHandler(sys.stdout),
        ],
    )
    log = logging.getLogger("hp-warranty-batch")
    main()