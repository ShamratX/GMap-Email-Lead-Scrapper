"""Lead qualification filters and priority scoring."""

from __future__ import annotations

import re
from typing import Any

from gmaps_scraper.config import FilterConfig

# Identifiable national/regional chains for the configured categories.
FRANCHISE_NAMES = (
    "1 800 got junk",
    "1800gotjunk",
    "allied van lines",
    "aptive",
    "aire serv",
    "ars rescue",
    "benjamin franklin plumbing",
    "bin there dump that",
    "blo blow dry",
    "budget truck",
    "certapro",
    "chatters",
    "chem dry",
    "christian brothers automotive",
    "college hunks",
    "color world painting",
    "cost cutters",
    "drybar",
    "european wax center",
    "fantastic sams",
    "firestone complete auto care",
    "first choice haircutters",
    "fish window cleaning",
    "five star painting",
    "great clips",
    "grease monkey",
    "hand and stone",
    "jiffy lube",
    "junk king",
    "lawn doctor",
    "maaco",
    "massage envy",
    "mayflower",
    "meineke",
    "men in kilts",
    "merry maids",
    "midas",
    "molly maid",
    "mr lube",
    "mr rooter",
    "north american van lines",
    "one hour heating",
    "orkin",
    "pep boys",
    "pods",
    "precision tune",
    "rainbow international",
    "regis salon",
    "rentokil",
    "rescue rooter",
    "roto rooter",
    "service experts",
    "servicemaster",
    "servpro",
    "smartstyle",
    "speedy auto",
    "sport clips",
    "sports clips",
    "spring green",
    "stanley steemer",
    "supercuts",
    "take 5 oil",
    "terminix",
    "the maids",
    "tru green",
    "trugreen",
    "two men and a truck",
    "u haul",
    "uhaul",
    "united van lines",
    "valvoline instant oil",
    "weed man",
    "window genie",
)

COMPLEX_CATEGORY_NEEDLES = (
    r"\bhospital\b",
    r"\bhotel\b",
    r"\bmotel\b",
    r"\bbank\b",
    r"\bcredit union\b",
    r"\binsurance\b",
    r"\bsoftware\b",
    r"\bapp developer\b",
    r"\be-?commerce\b",
    r"\bonline store\b",
    r"\bdepartment store\b",
    r"\bshopping mall\b",
    r"\bsupermarket\b",
    r"\bgrocery store\b",
    r"\bcar dealership\b",
    r"\bauto dealer\b",
    r"\bused car dealer\b",
    r"\breal estate\b",
    r"\buniversity\b",
    r"\bairport\b",
    r"\bgovernment\b",
    r"\bpharmacy\b",
    r"\brestaurant\b",
    r"\bcafe\b",
    r"\bnight club\b",
    r"\bsoftware company\b",
)

SERVICE_KEYWORDS = {
    "barber shop",
    "hair salon",
    "nail salon",
    "beauty salon",
    "car detailing",
    "auto repair",
    "cleaning service",
    "landscaping",
    "lawn care",
    "painting contractor",
    "pressure washing",
    "plumber",
    "electrician",
    "pest control",
    "moving company",
    "roofing contractor",
    "hvac contractor",
    "carpet cleaning",
    "window cleaning",
    "junk removal",
    "mobile car wash",
}

US_STATE_RE = re.compile(
    r"\b(AL|AK|AZ|AR|CA|CO|CT|DE|FL|GA|HI|IA|ID|IL|IN|KS|KY|LA|MA|MD|ME|MI|"
    r"MN|MO|MS|MT|NC|ND|NE|NH|NJ|NM|NV|NY|OH|OK|OR|PA|RI|SC|SD|TN|TX|UT|VA|"
    r"VT|WA|WI|WV|WY|DC)\b"
)
CA_PROVINCE_RE = re.compile(
    r"\b(AB|BC|MB|NB|NL|NS|NT|NU|ON|PE|QC|SK|YT|Ontario|Quebec|Alberta|"
    r"Manitoba|Saskatchewan|Canada)\b",
    re.I,
)
UK_HINT_RE = re.compile(
    r"\b(United Kingdom|England|Scotland|Wales|Northern Ireland|UK)\b"
    r"|[A-Z]{1,2}\d[A-Z\d]?\s*\d[A-Z]{2}\b",
    re.I,
)
COUNTRY_NAME_RE = {
    "IE": re.compile(r"(?<!Northern )\bIreland\b", re.I),
    "NL": re.compile(r"\bNetherlands\b", re.I),
    "DK": re.compile(r"\bDenmark\b", re.I),
    "SE": re.compile(r"\bSweden\b", re.I),
    "BE": re.compile(r"\bBelgium\b", re.I),
    "FI": re.compile(r"\bFinland\b", re.I),
    "SG": re.compile(r"\bSingapore\b", re.I),
    "OTHER": re.compile(
        r"\b(United States|USA|Canada|United Kingdom|England|Scotland|Wales|Northern Ireland|Australia)\b",
        re.I,
    ),
}
AU_HINT_RE = re.compile(
    r"\b(Australia|Australian|NSW|VIC|QLD|SA|WA|TAS|NT|ACT|"
    r"New South Wales|Victoria|Queensland|South Australia|"
    r"Western Australia|Tasmania|Northern Territory|"
    r"Australian Capital Territory)\b",
    re.I,
)


def _norm(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (value or "").lower()).strip()


def _as_float(value: Any) -> float | None:
    if value is None or value == "":
        return None
    try:
        return float(str(value).replace(",", "."))
    except (TypeError, ValueError):
        return None


def _as_int(value: Any) -> int | None:
    if value is None or value == "":
        return None
    try:
        return int(float(str(value).replace(",", "")))
    except (TypeError, ValueError):
        return None


def parse_relative_days(text: str) -> int | None:
    """Convert a Maps relative date ('3 weeks ago') into an approximate day count."""
    blob = (text or "").strip().lower()
    if not blob:
        return None
    if any(token in blob for token in ("just now", "today", "a minute", "minutes ago", "hour ago", "hours ago")):
        return 0
    if "yesterday" in blob:
        return 1
    match = re.search(r"(an?|\d+)\s+(minute|hour|day|week|month|year)s?\b", blob)
    if not match:
        return None
    raw_count, unit = match.group(1), match.group(2)
    count = 1 if raw_count in {"a", "an"} else int(raw_count)
    multipliers = {"minute": 0, "hour": 0, "day": 1, "week": 7, "month": 30, "year": 365}
    return count * multipliers[unit]


def is_franchise(name: str) -> bool:
    normalized = f" {_norm(name)} "
    for chain in FRANCHISE_NAMES:
        if f" {chain} " in normalized or normalized.strip() == chain:
            return True
    return False


def needs_complex_web(category: str, keyword: str) -> bool:
    blob = f"{category} {keyword}".lower()
    for pattern in COMPLEX_CATEGORY_NEEDLES:
        if re.search(pattern, blob, re.I):
            return True
    return False


def country_matches(address: str, country: str) -> bool:
    """Reject listings whose address clearly belongs to another country.

    Searches are already scoped to the selected country Maps + city, so a missing
    state/province hint is allowed; a conflicting country is not.
    """
    blob = address or ""
    has_canada = bool(re.search(r"\bCanada\b", blob, re.I) or (
        CA_PROVINCE_RE.search(blob) and not US_STATE_RE.search(blob)
    ))
    has_uk = bool(UK_HINT_RE.search(blob))
    has_au = bool(AU_HINT_RE.search(blob) or re.search(r"\bAustralia\b", blob, re.I))
    has_us = bool(
        re.search(r"\b(USA|United States)\b", blob, re.I) or US_STATE_RE.search(blob)
    )
    if country in COUNTRY_NAME_RE:
        # Newer countries: only reject an address that names a different country.
        if COUNTRY_NAME_RE[country].search(blob):
            return True
        return not any(
            pattern.search(blob) for code, pattern in COUNTRY_NAME_RE.items() if code != country
        )
    if country == "US":
        return not (has_canada or has_au or (has_uk and not has_us))
    if country == "CA":
        if re.search(
            r"\b(United Kingdom|England|Scotland|Wales|Australia)\b",
            blob,
            re.I,
        ):
            return False
        if has_us and not has_canada:
            return False
        return True
    if country == "UK":
        if re.search(
            r"\b(Canada|United States|USA|Australia)\b",
            blob,
            re.I,
        ):
            return False
        return True
    if country == "AU":
        if re.search(
            r"\b(Canada|United States|USA|United Kingdom|England|Scotland|Wales)\b",
            blob,
            re.I,
        ):
            return False
        return True
    return False

def is_independent(name: str) -> bool:
    if is_franchise(name):
        return False
    return True


def qualifies(lead: dict[str, Any], filters: FilterConfig) -> tuple[bool, str]:
    """Hard filters. Only True means the lead may be scored and exported."""
    website = (lead.get("website") or "").strip()
    if filters.require_website and not website:
        return False, "missing_website"

    phone = (lead.get("phone") or "").strip()
    if filters.require_phone and not phone:
        return False, "missing_phone"

    address = (lead.get("address") or "").strip()
    if filters.require_address and not address:
        return False, "missing_address"

    country = (lead.get("country") or "").upper()
    if country and not country_matches(address, country):
        return False, f"outside_target_country:{country}"

    status = (lead.get("business_status") or "").strip().lower()
    # Night/weekend "Closed · Opens …" stays operational. Only permanently
    # closed shops are dropped when require_open is true. Temporarily closed
    # (renovation etc.) is still collected.
    if filters.require_open and status == "permanently_closed":
        return False, f"not_open:{status}"

    name = (lead.get("business_name") or "").strip()
    if not name:
        return False, "missing_name"
    if filters.exclude_franchises and is_franchise(name):
        return False, "franchise"

    if filters.exclude_complex_web_needs and needs_complex_web(
        lead.get("category") or "", lead.get("keyword") or ""
    ):
        return False, "complex_web_needs"

    reviews = _as_int(lead.get("review_count"))
    if reviews is None:
        return False, "missing_review_count"
    if reviews < filters.min_reviews or reviews > filters.max_reviews:
        return False, f"review_count_out_of_range:{reviews}"

    rating = _as_float(lead.get("star_rating"))
    rating_unrestricted = filters.min_rating <= 0 and filters.max_rating >= 5
    if rating is None:
        if not rating_unrestricted:
            return False, "missing_rating"
    elif rating < filters.min_rating or rating > filters.max_rating:
        return False, f"rating_out_of_range:{rating}"

    return True, ""


def score_lead(lead: dict[str, Any], filters: FilterConfig) -> tuple[int, str]:
    """Priority score for businesses that already passed qualifies()."""
    score = 0
    if not (lead.get("website") or "").strip():
        score += 25
    if (lead.get("phone") or "").strip():
        score += 10

    reviews = _as_int(lead.get("review_count")) or 0
    if reviews <= filters.max_reviews:
        score += 5

    days = parse_relative_days(lead.get("latest_review_relative") or "")
    if days is not None and days <= filters.recent_review_days:
        score += 20
        lead["recent_review"] = "yes"
    else:
        lead["recent_review"] = "no" if days is not None else "unknown"

    photos = _as_int(lead.get("photo_count")) or 0
    if photos >= filters.prefer_min_photos:
        score += 15

    if is_independent(lead.get("business_name") or ""):
        score += 15

    keyword = (lead.get("keyword") or "").strip().lower()
    if keyword in SERVICE_KEYWORDS:
        score += 10

    if score >= 80:
        priority = "High"
    elif score >= 55:
        priority = "Medium"
    else:
        priority = "Low"
    return score, priority
