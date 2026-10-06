"""Google Maps DOM extraction using stable role / data-item-id attributes."""

from __future__ import annotations

import logging
import re
from typing import Any
from urllib.parse import quote_plus, unquote

from playwright.sync_api import Page, TimeoutError as PlaywrightTimeoutError

logger = logging.getLogger("gmaps_scraper")

END_OF_LIST_TEXT = "You've reached the end of the list"

EXTRACT_PLACE_JS = """
() => {
  const textOf = (el) => (el ? (el.innerText || el.textContent || "").trim() : "");
  const ariaOf = (el) => (el ? (el.getAttribute("aria-label") || "").trim() : "");
  const first = (selector) => document.querySelector(selector);

  const name = textOf(first("h1"));

  const addressBtn = first('button[data-item-id="address"]');
  let address = "";
  if (addressBtn) {
    const aria = ariaOf(addressBtn).replace(/^Address[:\\s]*/i, "").trim();
    const inner = addressBtn.querySelector(".Io6YTe, .fontBodyMedium, div[class]");
    // Prefer aria-label (usually English) over localized visible text.
    address = aria || textOf(inner) || textOf(addressBtn);
    address = address.replace(/^Address\\s*/i, "").replace(/\\n+/g, ", ").trim();
  }

  const phoneBtn = first('button[data-item-id^="phone"]');
  let phone = "";
  if (phoneBtn) {
    const itemId = phoneBtn.getAttribute("data-item-id") || "";
    const telMatch = itemId.match(/phone:tel:(.+)/i);
    if (telMatch) {
      try { phone = decodeURIComponent(telMatch[1]); } catch (e) { phone = telMatch[1]; }
    }
    if (!phone) {
      const phoneAria = ariaOf(phoneBtn).replace(/^Phone[:\\s]*/i, "").trim();
      const inner = phoneBtn.querySelector(".Io6YTe, .fontBodyMedium");
      phone = phoneAria || textOf(inner) || textOf(phoneBtn);
      phone = phone.replace(/^Phone\\s*/i, "").trim();
    }
  }

  const website = first('a[data-item-id="authority"]');
  const websiteUrl = website ? (website.href || "") : "";

  let email = "";
  const mailLink = first('a[href^="mailto:"]');
  if (mailLink) {
    email = (mailLink.getAttribute("href") || "").replace(/^mailto:/i, "").split("?")[0].trim();
    try { email = decodeURIComponent(email); } catch (e) {}
  }

  let rating = null;
  const ratingHidden = first("div.F7nice span[aria-hidden='true']");
  if (ratingHidden) {
    const parsed = parseFloat((ratingHidden.textContent || "").replace(",", "."));
    if (!Number.isNaN(parsed)) rating = parsed;
  }
  if (rating === null) {
    const star = document.querySelector('[aria-label*="star"]');
    const starMatch = ariaOf(star).match(/([0-9]+(?:[.,][0-9]+)?)/);
    if (starMatch) rating = parseFloat(starMatch[1].replace(",", "."));
  }
  if (rating === null) {
    const f7 = first("div.F7nice");
    if (f7) {
      const f7Match = textOf(f7).match(/([0-9]+(?:[.,][0-9]+)?)/);
      if (f7Match) rating = parseFloat(f7Match[1].replace(",", "."));
    }
  }

  let reviewCount = null;
  const parseReviews = (blob) => {
    if (!blob) return null;
    const cleaned = String(blob).replace(/,/g, " ");
    // "123 reviews", "1 review", aria "7 reviews"
    let match = cleaned.match(/(\\d+)\\s*reviews?/i);
    if (match) return parseInt(match[1], 10);
    // Common Maps header: "5.0(7)" / "5.0 (7)" / "5,0(7)"
    match = cleaned.match(/\\d+(?:[.,]\\d+)?\\s*\\(\\s*(\\d+)\\s*\\)/);
    if (match) return parseInt(match[1], 10);
    return null;
  };

  const reviewCandidates = [
    first("div.F7nice"),
    first("div.F7nice span[aria-label*='review']"),
    first("div.F7nice span[aria-label*='Review']"),
    first("button[aria-label*='review']"),
    first("button[jsaction*='pane.rating.moreReviews']"),
    first("button[jsaction*='pane.reviewChart.moreReviews']"),
    first("span[aria-label*='reviews']"),
    first("span[aria-label*='Reviews']"),
  ].filter(Boolean);

  for (const el of reviewCandidates) {
    const parsed = parseReviews(`${ariaOf(el)} ${textOf(el)}`);
    if (parsed !== null) {
      reviewCount = parsed;
      break;
    }
  }

  // Fallback: rating row near the title often renders "5.0 (7)" with no "reviews" word.
  if (reviewCount === null) {
    const header = first("div.TIHn2") || first("div.lMbq3e") || first("h1")?.parentElement;
    if (header) {
      reviewCount = parseReviews(textOf(header) + " " + ariaOf(header));
    }
  }

  const pageText = document.body ? (document.body.innerText || "") : "";
  let businessStatus = "operational";
  if (/permanently closed/i.test(pageText)) {
    businessStatus = "permanently_closed";
  } else if (/temporarily closed/i.test(pageText)) {
    businessStatus = "temporarily_closed";
  }

  let category = "";
  const categoryBtn = first('button[jsaction*="pane.rating.category"]')
    || first('button[jsaction*="category"]');
  if (categoryBtn) category = textOf(categoryBtn);

  let photoCount = null;
  const labeled = Array.from(document.querySelectorAll("[aria-label]"));
  for (const el of labeled) {
    const label = ariaOf(el);
    const photoMatch = label.match(/([\\d,]+)\\s+photos?/i);
    if (photoMatch) {
      const parsed = parseInt(photoMatch[1].replace(/,/g, ""), 10);
      if (!Number.isNaN(parsed)) {
        photoCount = Math.max(photoCount || 0, parsed);
      }
    }
  }

  let latestReviewRelative = "";
  const dateSelectors = [".rsqaWe", "span.xRkPPb", '[class*="rsqaWe"]'];
  for (const sel of dateSelectors) {
    const el = first(sel);
    if (el && textOf(el)) {
      latestReviewRelative = textOf(el);
      break;
    }
  }
  if (!latestReviewRelative) {
    const spans = Array.from(document.querySelectorAll("span"));
    for (const span of spans) {
      const t = textOf(span);
      if (t.length < 36 && /(ago|yesterday|today)$/i.test(t) && /(minute|hour|day|week|month|year|yesterday|today)/i.test(t)) {
        latestReviewRelative = t;
        break;
      }
    }
  }

  let whatsappFound = false;
  let whatsappChecked = false;
  if (first("h1")) {
    whatsappChecked = true;
    const nodes = document.querySelectorAll("a[href], button, [aria-label], [data-item-id]");
    for (const el of nodes) {
      const href = (el.getAttribute("href") || "").toLowerCase();
      const itemId = (el.getAttribute("data-item-id") || "").toLowerCase();
      const aria = (el.getAttribute("aria-label") || "").toLowerCase();
      if (
        href.includes("wa.me") ||
        href.includes("api.whatsapp.com") ||
        href.includes("whatsapp.com/send") ||
        itemId.includes("whatsapp") ||
        /\\bwhatsapp\\b/.test(aria)
      ) {
        whatsappFound = true;
        break;
      }
    }
  }

  return {
    name,
    address,
    phone,
    websiteUrl,
    email,
    rating,
    reviewCount,
    mapsUrl: location.href,
    businessStatus,
    category,
    photoCount,
    latestReviewRelative,
    whatsappFound,
    whatsappChecked,
  };
}
"""


def extract_place_id(url: str) -> str:
    """Stable Google Maps place id from a listing URL, if present."""
    if not url:
        return ""
    decoded = unquote(url)
    hex_id = re.search(r"1s(0x[0-9a-f]+:0x[0-9a-f]+)", decoded, re.I)
    if hex_id:
        return hex_id.group(1).lower()
    chij = re.search(r"1s(ChIJ[\w-]+)", decoded)
    if chij:
        return chij.group(1)
    return ""


def listing_dedupe_key(href: str) -> str:
    """Collapse equivalent Maps listing links (query noise, duplicate cards)."""
    place_id = extract_place_id(href)
    if place_id:
        return f"id:{place_id}"
    cleaned = (href or "").split("?")[0].split("&")[0].rstrip("/").lower()
    return cleaned


COLLECT_FEED_CARDS_JS = r"""
() => {
  const nodes = Array.from(document.querySelectorAll('a[href*="/maps/place/"]'));
  const seen = new Set();
  const results = [];

  const cardRoot = (a) =>
    a.closest('[role="article"]') ||
    a.closest("div.Nv2PK") ||
    a.closest("div.bfdHYd") ||
    a.parentElement;

  const detectWebsiteIcon = (root, placeHref) => {
    if (!root) return false;
    const els = Array.from(
      root.querySelectorAll("a, button, [aria-label], [data-value], [data-tooltip], [jsaction]")
    );
    for (const el of els) {
      const href = (el.getAttribute("href") || "").trim();
      if (href && placeHref && href.split("?")[0] === placeHref.split("?")[0]) {
        continue; // main place link, not the Website button
      }
      const blob = [
        el.getAttribute("aria-label") || "",
        el.getAttribute("data-value") || "",
        el.getAttribute("data-tooltip") || "",
        el.getAttribute("jslog") || "",
        el.textContent || "",
      ]
        .join(" ")
        .toLowerCase()
        .replace(/\s+/g, " ");

      if (
        /\bwebsite\b/.test(blob) ||
        /\bvisit website\b/.test(blob) ||
        /\bweb site\b/.test(blob)
      ) {
        return true;
      }

      const hrefLower = href.toLowerCase();
      if (!hrefLower) continue;
      if (hrefLower.includes("google.") && hrefLower.includes("url?") && /[?&]q=/.test(hrefLower)) {
        return true;
      }
      if (
        /^https?:\/\//.test(hrefLower) &&
        !hrefLower.includes("google.") &&
        !hrefLower.includes("/maps/")
      ) {
        return true;
      }
    }
    return false;
  };

  for (const a of nodes) {
    const href = a.getAttribute("href") || "";
    if (!href.includes("/maps/place/")) continue;
    const key = href.split("&")[0];
    if (seen.has(key)) continue;
    seen.add(key);

    const aria = a.getAttribute("aria-label") || "";
    const card = cardRoot(a);
    const text = `${aria}\n${card ? card.innerText || "" : ""}`;
    const compact = text.replace(/,/g, " ");
    let reviewCount = null;
    const reviewMatch = compact.match(/(\d+)\s*reviews?/i);
    if (reviewMatch) {
      reviewCount = parseInt(reviewMatch[1], 10);
    } else {
      const paren = compact.match(/\((\d+)\)/);
      if (paren) reviewCount = parseInt(paren[1], 10);
    }
    let rating = null;
    const starMatch = compact.match(/(\d+(?:\.\d+)?)\s*stars?/i);
    if (starMatch) {
      rating = parseFloat(starMatch[1]);
    } else {
      const rated = compact.match(/(\d+(?:\.\d+)?)\s*\(\s*\d+\s*\)/);
      if (rated) rating = parseFloat(rated[1]);
    }

    results.push({
      href,
      reviewCount,
      rating,
      hasWebsite: detectWebsiteIcon(card, href),
    });
  }
  return results;
}
"""


def encode_query(keyword: str, location: str) -> str:
    return quote_plus(f"{keyword} in {location}")


def _listing_locator(page: Page):
    feed = page.locator('div[role="feed"]')
    if feed.count() > 0:
        links = feed.locator('a[href*="/maps/place/"]')
        if links.count() > 0:
            return links
    return page.locator('a.hfpxzc, a[href*="/maps/place/"]')


def reached_end_of_list(page: Page) -> bool:
    try:
        body_text = page.locator('div[role="feed"]').inner_text(timeout=2000)
        return END_OF_LIST_TEXT.lower() in body_text.lower()
    except Exception:
        return False


def collect_listings(page: Page, max_results: int, delay) -> list[dict[str, Any]]:
    """Scroll the results feed and collect cards with review/rating/website icon.

    Listings outside the review range, or cards that already show a Website
    icon, can be skipped by the caller without opening the place page.
    max_results <= 0 means no cap.
    """
    cards: list[dict[str, Any]] = []
    seen: set[str] = set()
    stagnant_rounds = 0
    unlimited = max_results <= 0
    scroll_limit = 2000 if unlimited else 40

    for _ in range(scroll_limit):
        raw_cards = page.evaluate(COLLECT_FEED_CARDS_JS)
        new_this_round = 0
        for raw in raw_cards:
            href = raw.get("href") or ""
            if "/maps/place/" not in href:
                continue
            key = listing_dedupe_key(href)
            if not key or key in seen:
                continue
            seen.add(key)
            new_this_round += 1
            cards.append(
                {
                    "url": href.split("&")[0],
                    "review_count": raw.get("reviewCount"),
                    "rating": raw.get("rating"),
                    "has_website": bool(raw.get("hasWebsite")),
                }
            )
            if not unlimited and len(cards) >= max_results:
                return cards

        if reached_end_of_list(page):
            break

        feed = page.locator('div[role="feed"]').first
        try:
            if feed.count() > 0:
                feed.evaluate("el => { el.scrollTop = el.scrollHeight; }")
            else:
                page.mouse.wheel(0, 2400)
        except Exception:
            page.mouse.wheel(0, 2400)

        delay.sleep(marker="feed_scroll")
        if new_this_round == 0:
            stagnant_rounds += 1
            if stagnant_rounds >= 3:
                break
        else:
            stagnant_rounds = 0

    if unlimited:
        return cards
    return cards[:max_results]


def collect_listing_urls(page: Page, max_results: int, delay) -> list[str]:
    return [card["url"] for card in collect_listings(page, max_results, delay)]


def _english_address(address: str) -> str:
    """Replace localized country labels (e.g. Bengali) with English."""
    text = re.sub(r"\s+", " ", (address or "")).strip()
    if not text:
        return ""
    replacements = (
        ("মার্কিন যুক্তরাষ্ট্র", "United States"),
        ("যুক্তরাষ্ট্র", "United States"),
        ("কানাডা", "Canada"),
        ("যুক্তরাজ্য", "United Kingdom"),
        ("গ্রেট ব্রিটেন", "United Kingdom"),
        ("ইংল্যান্ড", "England"),
    )
    for src, dst in replacements:
        text = text.replace(src, dst)
    # Drop any remaining Bengali script fragments.
    text = re.sub(r"[\u0980-\u09FF]+", "", text)
    text = re.sub(r"\s+,", ",", text)
    text = re.sub(r",\s*,+", ",", text)
    return re.sub(r"\s+", " ", text).strip(" ,")


def extract_place(page: Page, country: str = "") -> dict[str, Any]:
    try:
        page.wait_for_selector("h1", timeout=12000)
    except PlaywrightTimeoutError:
        logger.debug("Place panel did not render an h1")

    raw = page.evaluate(EXTRACT_PLACE_JS)
    name = (raw.get("name") or "").strip()
    address = _english_address(raw.get("address") or "")
    phone = _normalize_phone(raw.get("phone") or "", country)
    website = (raw.get("websiteUrl") or "").strip()
    if website.startswith("https://www.google.") and "url?q=" in website:
        website = website  # still counts as a website link

    status = (raw.get("businessStatus") or "operational").strip().lower()
    photo_count = raw.get("photoCount")
    try:
        photo_count = int(photo_count) if photo_count is not None else None
    except (TypeError, ValueError):
        photo_count = None

    rating = raw.get("rating")
    try:
        rating = float(rating) if rating is not None else None
    except (TypeError, ValueError):
        rating = None

    return {
        "business_name": name,
        "phone": phone,
        "address": address,
        "star_rating": rating,
        "review_count": raw.get("reviewCount"),
        "website": website,
        "email": (raw.get("email") or "").strip(),
        "maps_url": raw.get("mapsUrl") or page.url,
        "business_status": status,
        "category": (raw.get("category") or "").strip(),
        "photo_count": photo_count,
        "latest_review_relative": (raw.get("latestReviewRelative") or "").strip(),
        "whatsapp": _whatsapp_status(raw),
    }


def _whatsapp_status(raw: dict[str, Any]) -> str:
    """Report only what the listing shows. Never infer from the phone number alone."""
    if raw.get("whatsappFound"):
        return "✅ WhatsApp"
    if raw.get("whatsappChecked"):
        return "No"
    return "Unknown"


COUNTRY_CALLING_CODES = {
    "US": "1",
    "CA": "1",
    "UK": "44",
    "AU": "61",
    "IE": "353",
    "NL": "31",
    "DK": "45",
    "SE": "46",
    "BE": "32",
    "FI": "358",
    "SG": "65",
}

# Countries added after US/CA/UK/AU: generic national-number handling.
EUROPE_ASIA_CODES = {"IE", "NL", "DK", "SE", "BE", "FI", "SG"}


def _normalize_phone(value: str, country: str = "") -> str:
    """Return E.164 numbers: +1 US/CA, +44 UK, +61 AU."""
    value = unquote(value).strip()
    value = re.sub(r"^(Phone[:\s]*)", "", value, flags=re.I)
    value = value.replace("tel:", "")
    value = re.split(r"(?i)\s*(?:ext\.?|x|extension)\s*", value, maxsplit=1)[0]
    digits = re.sub(r"\D", "", value)
    if not digits:
        return ""
    if digits.startswith("00"):
        digits = digits[2:]

    country = (country or "").upper()
    code = COUNTRY_CALLING_CODES.get(country, "")

    if country in EUROPE_ASIA_CODES:
        # Strip the calling code when present (7+ national digits follow), then any trunk 0.
        national = digits[len(code):] if digits.startswith(code) and len(digits) >= len(code) + 7 else digits
        national = national.lstrip("0")
        return f"+{code}{national}" if national else ""

    if digits.startswith("1") and len(digits) == 11:
        return f"+{digits}"
    if digits.startswith("44") and len(digits) >= 11:
        return f"+{digits}"
    if digits.startswith("61") and len(digits) >= 10:
        return f"+{digits}"

    if code == "1":
        national = digits[1:] if digits.startswith("1") and len(digits) > 10 else digits
        if len(national) == 10:
            return f"+1{national}"
        if len(digits) == 10:
            return f"+1{digits}"
    elif code == "44":
        national = digits[2:] if digits.startswith("44") else digits
        if national.startswith("0"):
            national = national[1:]
        if 9 <= len(national) <= 10:
            return f"+44{national}"
    elif code == "61":
        national = digits[2:] if digits.startswith("61") else digits
        if national.startswith("0"):
            national = national[1:]
        if 8 <= len(national) <= 9:
            return f"+61{national}"

    if value.startswith("+") and digits:
        return f"+{digits}"
    if code and digits:
        return f"+{code}{digits}"
    return f"+{digits}" if digits else ""