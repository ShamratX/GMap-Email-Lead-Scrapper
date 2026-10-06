"""Playwright browser setup, consent handling, and navigation helpers."""

from __future__ import annotations

import logging
import random
from typing import TYPE_CHECKING

from playwright.sync_api import Page, TimeoutError as PlaywrightTimeoutError

from gmaps_scraper.config import MAPS_BASE_URLS

if TYPE_CHECKING:
    from playwright.sync_api import Browser, BrowserContext, Playwright

logger = logging.getLogger("gmaps_scraper")

USER_AGENTS = [
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/127.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36",
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36",
]

CONSENT_BUTTONS = [
    'button:has-text("Accept all")',
    'button:has-text("I agree")',
    'button:has-text("Accept")',
    'button[aria-label="Accept all"]',
    "#L2AGLb",
    "button#L2AGLb",
]


def launch_browser(playwright: Playwright, headless: bool, slow_mo_ms: int) -> Browser:
    options = {
        "headless": headless,
        "slow_mo": slow_mo_ms,
        "args": [
            "--disable-blink-features=AutomationControlled",
            "--disable-dev-shm-usage",
            "--no-sandbox",
        ],
    }
    try:
        return playwright.chromium.launch(**options)
    except Exception as bundled_error:
        for channel in ("chrome", "msedge"):
            try:
                browser = playwright.chromium.launch(channel=channel, **options)
                logger.info("Using system browser: %s", channel)
                return browser
            except Exception:
                continue
        raise RuntimeError(
            "Could not start Chromium. In this folder run:\n"
            "  python -m playwright install chromium\n"
            f"Details: {bundled_error}"
        ) from bundled_error


def new_context(browser: Browser, timeout_ms: int, country: str) -> BrowserContext:
    locale = {
        "US": "en-US",
        "CA": "en-CA",
        "UK": "en-GB",
        "AU": "en-AU",
        "IE": "en-IE",
        "NL": "en-NL",
        "DK": "en-DK",
        "SE": "en-SE",
        "BE": "en-BE",
        "FI": "en-FI",
        "SG": "en-SG",
    }.get(country, "en-US")
    context = browser.new_context(
        locale=locale,
        user_agent=random.choice(USER_AGENTS),
        viewport={"width": 1366, "height": 900},
        extra_http_headers={"Accept-Language": "en-US,en;q=0.9"},
    )
    context.set_default_timeout(timeout_ms)
    context.set_default_navigation_timeout(timeout_ms)
    return context


def dismiss_consent(page: Page) -> None:
    """Handle Google's cookie / consent dialogs on the page and nested frames."""
    for selector in CONSENT_BUTTONS:
        try:
            locator = page.locator(selector).first
            if locator.is_visible(timeout=1500):
                locator.click(timeout=2000)
                page.wait_for_timeout(800)
                logger.debug("Accepted consent via %s", selector)
                return
        except PlaywrightTimeoutError:
            continue
        except Exception:
            continue

    for frame in page.frames:
        if frame == page.main_frame:
            continue
        for selector in CONSENT_BUTTONS:
            try:
                locator = frame.locator(selector).first
                if locator.is_visible(timeout=1200):
                    locator.click(timeout=2000)
                    page.wait_for_timeout(800)
                    logger.debug("Accepted consent in iframe via %s", selector)
                    return
            except Exception:
                continue


def open_search(page: Page, country: str, query: str) -> None:
    base = MAPS_BASE_URLS[country]
    gl = {
        "US": "us",
        "CA": "ca",
        "UK": "uk",
        "AU": "au",
        "IE": "ie",
        "NL": "nl",
        "DK": "dk",
        "SE": "se",
        "BE": "be",
        "FI": "fi",
        "SG": "sg",
    }.get(country, "us")
    url = f"{base}/search/{query}?hl=en&gl={gl}"
    page.goto(url, wait_until="domcontentloaded")
    dismiss_consent(page)
    try:
        page.wait_for_selector('div[role="feed"], input#searchboxinput, h1', timeout=20000)
    except PlaywrightTimeoutError:
        dismiss_consent(page)
        page.wait_for_selector('div[role="feed"], input#searchboxinput', timeout=15000)
