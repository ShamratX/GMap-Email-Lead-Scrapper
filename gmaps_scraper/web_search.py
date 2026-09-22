"""Find an official website when Google Maps has no website link."""

from __future__ import annotations

import logging
import re
from html import unescape
from urllib.error import URLError
from urllib.parse import parse_qs, quote_plus, unquote, urlparse
from urllib.request import Request, urlopen

logger = logging.getLogger("gmaps_scraper")

_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36"
)
_SKIP_HOSTS = {
    "facebook.com",
    "fb.com",
    "linkedin.com",
    "instagram.com",
    "twitter.com",
    "x.com",
    "youtube.com",
    "tiktok.com",
    "pinterest.com",
    "yelp.com",
    "bbb.org",
    "yellowpages.com",
    "yp.com",
    "angi.com",
    "angieslist.com",
    "thumbtack.com",
    "nextdoor.com",
    "tripadvisor.com",
    "houzz.com",
    "homeadvisor.com",
    "mapquest.com",
    "wikipedia.org",
    "duckduckgo.com",
    "google.com",
    "google.ca",
    "google.co.uk",
    "google.com.au",
    "bing.com",
    "apple.com",
    "play.google.com",
    "maps.google.com",
    "crunchbase.com",
    "bloomberg.com",
    "reuters.com",
    "forbes.com",
    "nytimes.com",
    "washingtonpost.com",
    "cnn.com",
    "bbc.com",
    "bbc.co.uk",
    "theguardian.com",
    "inquirer.com",
    "suntimes.com",
    "toledoblade.com",
    "patch.com",
    "manta.com",
    "superpages.com",
    "whitepages.com",
    "spokeo.com",
    "zoominfo.com",
    "dnb.com",
}
_STOP_NAME_WORDS = {
    "the",
    "and",
    "of",
    "for",
    "llc",
    "inc",
    "ltd",
    "co",
    "company",
    "corp",
    "corporation",
    "services",
    "service",
    "plumbing",
    "hvac",
    "a",
    "an",
}


def _normalize_href(href: str) -> str:
    text = unescape((href or "").strip())
    if not text:
        return ""
    if text.startswith("//"):
        text = "https:" + text
    elif text.startswith("/"):
        text = "https://html.duckduckgo.com" + text
    return _unwrap(text)


def _unwrap(url: str) -> str:
    text = (url or "").strip()
    if not text:
        return ""
    try:
        parts = urlparse(text)
    except ValueError:
        return text
    host = (parts.netloc or "").lower()
    if "duckduckgo.com" in host and "/l/" in (parts.path or ""):
        q = parse_qs(parts.query).get("uddg") or []
        if q:
            return unquote(q[0])
    if "google." in host and parts.path.startswith("/url"):
        q = parse_qs(parts.query)
        for key in ("q", "url"):
            values = q.get(key) or []
            if values and values[0].strip():
                return unquote(values[0].strip())
    return text


def _host_ok(url: str) -> bool:
    try:
        host = (urlparse(url).netloc or "").lower()
    except ValueError:
        return False
    if host.startswith("www."):
        host = host[4:]
    if not host:
        return False
    for bad in _SKIP_HOSTS:
        if host == bad or host.endswith("." + bad):
            return False
    return True


def _name_tokens(business_name: str) -> list[str]:
    raw = re.findall(r"[a-z0-9]+", (business_name or "").lower())
    return [tok for tok in raw if len(tok) >= 3 and tok not in _STOP_NAME_WORDS]


def _website_match_score(url: str, business_name: str) -> int:
    """Higher when the domain looks like the business name (more authentic)."""
    try:
        host = (urlparse(url).netloc or "").lower()
    except ValueError:
        return 0
    if host.startswith("www."):
        host = host[4:]
    score = 0
    tokens = _name_tokens(business_name)
    if not tokens:
        return 0
    matched = 0
    for tok in tokens:
        if tok in host:
            matched += 1
            score += 20 if len(tok) >= 5 else 10
    if matched == 0:
        score -= 15
    if matched >= 2 or (matched == 1 and len(tokens) == 1):
        score += 25
    # Free website builders are weaker authenticity signals.
    if "wixsite.com" in host or "squarespace.com" in host or "weebly.com" in host:
        score -= 10
    return score


def find_websites_for_business(
    business_name: str,
    city: str = "",
    *,
    limit: int = 5,
) -> list[str]:
    """DuckDuckGo HTML search → external website URLs ranked by name match."""
    name = re.sub(r"\s+", " ", (business_name or "").strip())
    place = re.sub(r"\s+", " ", (city or "").strip())
    if not name:
        return []
    parts = [name]
    if place:
        parts.append(place)
    parts.append("official website")
    query = quote_plus(" ".join(parts))
    url = f"https://html.duckduckgo.com/html/?q={query}"
    request = Request(
        url,
        headers={"User-Agent": _USER_AGENT, "Accept": "text/html"},
        method="GET",
    )
    try:
        with urlopen(request, timeout=12) as response:
            html = response.read(400_000).decode("utf-8", errors="ignore")
    except (URLError, TimeoutError, OSError) as exc:
        logger.warning("Web search failed for %s: %s", name, exc)
        return []

    html = unescape(html)
    found: list[str] = []
    seen: set[str] = set()
    patterns = (
        r'class="result__a"[^>]*href="([^"]+)"',
        r'href="([^"]*uddg=[^"]+)"',
        r'href="(https?://[^"]+)"',
    )
    for pattern in patterns:
        for match in re.finditer(pattern, html, flags=re.I):
            href = _normalize_href(match.group(1))
            if not href.startswith("http"):
                continue
            if not _host_ok(href):
                continue
            key = href.rstrip("/").lower()
            if key in seen:
                continue
            seen.add(key)
            found.append(href)

    found.sort(key=lambda item: _website_match_score(item, name), reverse=True)
    # Drop very weak mismatches when stronger candidates exist.
    if found:
        best = _website_match_score(found[0], name)
        if best >= 20:
            found = [u for u in found if _website_match_score(u, name) >= 10]

    found = found[:limit]
    logger.info("Web search for %r (%s) -> %s candidates", name, place or "no city", len(found))
    return found
