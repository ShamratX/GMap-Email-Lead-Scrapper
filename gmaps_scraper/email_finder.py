"""Fetch a business website and pull a contact email when present."""

from __future__ import annotations

import logging
import random
import re
import socket
import struct
from html import unescape
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, unquote, urljoin, urlparse, urlunparse
from urllib.request import Request, urlopen

logger = logging.getLogger("gmaps_scraper")

EMAIL_RE = re.compile(
    r"(?<![A-Za-z0-9._%+\-])([A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,24})(?![A-Za-z0-9._%+\-])"
)
MAILTO_RE = re.compile(r"mailto:([^\"'\s>?]+)", re.I)
# Practical format: local@domain.tld (no consecutive dots, valid labels).
FORMAT_RE = re.compile(
    r"^[A-Za-z0-9](?:[A-Za-z0-9._%+\-]*[A-Za-z0-9])?@"
    r"(?:[A-Za-z0-9](?:[A-Za-z0-9\-]*[A-Za-z0-9])?\.)+[A-Za-z]{2,24}$"
)

_SKIP_LOCAL = {
    "noreply",
    "no-reply",
    "donotreply",
    "do-not-reply",
    "mailer-daemon",
    "postmaster",
    "webmaster",
    "hostmaster",
    "abuse",
    "spam",
    "support+noreply",
    "privacy",
    "legal",
    "compliance",
    "bounce",
    "devnull",
    "null",
    "test",
    "testing",
    "sample",
    "demo",
    "placeholder",
}
_SKIP_DOMAINS = {
    "example.com",
    "example.org",
    "email.com",
    "domain.com",
    "sentry.io",
    "wixpress.com",
    "sentry-next.wixpress.com",
    "googleapis.com",
    "google.com",
    "gstatic.com",
    "schema.org",
    "w3.org",
    "github.com",
    "cloudflare.com",
    "squarespace.com",
    "readymag.com",
    "godaddy.com",
    "secureserver.net",
    "wordpress.com",
    "blogger.com",
    "blogspot.com",
    "mailinator.com",
    "guerrillamail.com",
    "tempmail.com",
    "10minutemail.com",
    "yopmail.com",
    "trashmail.com",
    "sharklasers.com",
    "getnada.com",
}
_SHARED_INBOX = {
    "gmail.com",
    "googlemail.com",
    "yahoo.com",
    "yahoo.co.uk",
    "yahoo.ca",
    "yahoo.com.au",
    "outlook.com",
    "hotmail.com",
    "hotmail.co.uk",
    "live.com",
    "msn.com",
    "aol.com",
    "icloud.com",
    "me.com",
    "mac.com",
    "proton.me",
    "protonmail.com",
    "ymail.com",
    "mail.com",
    "gmx.com",
    "gmx.net",
}
_SKIP_EXTS = (".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".css", ".js", ".map")
_CONTACT_PATHS = (
    "/contact",
    "/contact-us",
    "/contactus",
    "/contact.html",
    "/contact-us.html",
    "/get-in-touch",
    "/about",
    "/about-us",
    "/aboutus",
    "/about.html",
)
_CONTACT_LOCALS = {
    "info",
    "contact",
    "hello",
    "office",
    "admin",
    "sales",
    "enquiries",
    "enquiry",
    "inquiry",
    "support",
    "service",
    "bookings",
    "booking",
    "appointments",
    "owner",
    "team",
}
_MIN_AUTH_SCORE = 45
_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36"
)
_TIMEOUT_SEC = 8
_MAX_BYTES = 500_000
_MX_CACHE: dict[str, bool] = {}
_MAIL_STRENGTH_CACHE: dict[str, int] = {}
_DNS_SERVERS = ("8.8.8.8", "1.1.1.1")


def unwrap_website_url(url: str) -> str:
    """Resolve Google redirect wrappers to the real destination URL."""
    text = (url or "").strip()
    if not text:
        return ""
    try:
        parts = urlparse(text)
    except ValueError:
        return text
    host = (parts.netloc or "").lower()
    if "google." in host and parts.path.startswith("/url"):
        query = parse_qs(parts.query)
        for key in ("q", "url"):
            values = query.get(key) or []
            if values and values[0].strip():
                return unquote(values[0].strip())
    return text


def _site_domain(url: str) -> str:
    try:
        host = (urlparse(url).netloc or "").lower()
    except ValueError:
        return ""
    if host.startswith("www."):
        host = host[4:]
    return host


def _is_plausible_email(email: str, site_domain: str = "") -> bool:
    value = (email or "").strip().lower().rstrip(".")
    if not value or "@" not in value:
        return False
    if not FORMAT_RE.match(value):
        return False
    if ".." in value or value.startswith(".") or value.endswith("."):
        return False
    if any(value.endswith(ext) for ext in _SKIP_EXTS):
        return False
    local, _, domain = value.partition("@")
    if not local or not domain or "." not in domain:
        return False
    if local in _SKIP_LOCAL or local.startswith("noreply") or local.startswith("no-reply"):
        return False
    if domain in _SKIP_DOMAINS or domain.endswith(".png") or domain.endswith(".jpg"):
        return False
    for bad in _SKIP_DOMAINS:
        if domain == bad or domain.endswith("." + bad):
            return False
    if site_domain:
        same = domain == site_domain or domain.endswith("." + site_domain)
        shared = domain in _SHARED_INBOX
        # Drop random third-party addresses scraped from widgets/ads.
        if not same and not shared:
            return False
    return True


def _encode_dns_name(domain: str) -> bytes:
    parts: list[bytes] = []
    for label in domain.rstrip(".").split("."):
        raw = label.encode("idna")
        if not raw or len(raw) > 63:
            raise ValueError("invalid DNS label")
        parts.append(bytes([len(raw)]) + raw)
    return b"".join(parts) + b"\x00"


def _dns_has_records(domain: str, rtype: int, nameserver: str, timeout: float = 3.0) -> bool:
    """UDP DNS query. rtype 15=MX, 1=A, 28=AAAA."""
    try:
        qname = _encode_dns_name(domain.lower())
    except ValueError:
        return False
    tid = random.randint(0, 65535)
    header = struct.pack(">HHHHHH", tid, 0x0100, 1, 0, 0, 0)
    packet = header + qname + struct.pack(">HH", rtype, 1)
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.settimeout(timeout)
    try:
        sock.sendto(packet, (nameserver, 53))
        data, _ = sock.recvfrom(4096)
    except OSError:
        return False
    finally:
        sock.close()
    if len(data) < 12:
        return False
    resp_id, flags, _qd, ancount, _ns, _ar = struct.unpack(">HHHHHH", data[:12])
    if resp_id != tid:
        return False
    rcode = flags & 0xF
    if rcode != 0:
        return False
    return ancount > 0


def domain_mail_strength(domain: str) -> int:
    """2 = MX present (best), 1 = A/AAAA only, 0 = no mail path."""
    host = (domain or "").strip().lower().rstrip(".")
    if not host or "." not in host:
        return 0
    cached = _MAIL_STRENGTH_CACHE.get(host)
    if cached is not None:
        return cached

    strength = 0
    for ns in _DNS_SERVERS:
        if _dns_has_records(host, 15, ns):  # MX
            strength = 2
            break
        if strength == 0 and (
            _dns_has_records(host, 1, ns) or _dns_has_records(host, 28, ns)
        ):
            strength = 1
    if strength == 0:
        try:
            socket.getaddrinfo(host, None)
            strength = 1
        except OSError:
            strength = 0

    _MAIL_STRENGTH_CACHE[host] = strength
    _MX_CACHE[host] = strength >= 2
    return strength


def domain_accepts_mail(domain: str) -> bool:
    """True when domain has MX, or A/AAAA fallback (common for small hosts)."""
    return domain_mail_strength(domain) >= 1


def is_deliverable_email(email: str) -> bool:
    """Format + mail-routing check. Prefer MX; allow A-only as weak fallback."""
    value = (email or "").strip().lower().rstrip(".")
    if not _is_plausible_email(value):
        return False
    _, _, domain = value.partition("@")
    strength = domain_mail_strength(domain)
    if strength <= 0:
        logger.info("Email failed MX/DNS check: %s", value)
        return False
    # Custom domains without MX are often dead / parked — reject.
    if domain not in _SHARED_INBOX and strength < 2:
        logger.info("Email rejected (no MX on custom domain): %s", value)
        return False
    return True


def _path_is_contact(url: str) -> bool:
    path = (urlparse(url).path or "/").lower()
    return any(
        token in path
        for token in (
            "contact",
            "about",
            "get-in-touch",
            "reach-us",
            "enquire",
            "inquiry",
        )
    )


def _score_email(
    email: str,
    site_domain: str,
    *,
    from_mailto: bool = False,
    from_contact_page: bool = False,
) -> int:
    value = email.lower()
    local, _, domain = value.partition("@")
    score = 0
    same = bool(site_domain) and (
        domain == site_domain or domain.endswith("." + site_domain)
    )
    if same:
        score += 55
    elif domain in _SHARED_INBOX:
        score += 12
    else:
        score -= 40

    if local in _CONTACT_LOCALS:
        score += 25
    elif local.startswith("info") or local.startswith("contact") or local.startswith("hello"):
        score += 15

    if from_mailto:
        score += 30
    if from_contact_page:
        score += 25

    strength = domain_mail_strength(domain)
    if strength >= 2:
        score += 20
    elif strength == 1:
        score += 5

    # Long random locals (tracking) are weak.
    if len(local) > 28 or local.count(".") > 2:
        score -= 15
    return score


def extract_emails_from_html(
    html: str,
    site_domain: str = "",
    *,
    from_contact_page: bool = False,
) -> list[str]:
    """Return unique authentic emails found in HTML, best-first."""
    text = unescape(html or "")
    found: list[tuple[str, int]] = []
    seen: set[str] = set()

    for match in MAILTO_RE.finditer(text):
        raw = unquote(match.group(1)).split("?")[0].strip().strip("'\"")
        email = raw.lower()
        if email in seen or not _is_plausible_email(email, site_domain):
            continue
        seen.add(email)
        score = _score_email(
            email,
            site_domain,
            from_mailto=True,
            from_contact_page=from_contact_page,
        )
        found.append((email, score))

    for match in EMAIL_RE.finditer(text):
        email = match.group(1).lower().rstrip(".")
        if email in seen or not _is_plausible_email(email, site_domain):
            continue
        seen.add(email)
        score = _score_email(
            email,
            site_domain,
            from_mailto=False,
            from_contact_page=from_contact_page,
        )
        found.append((email, score))

    found.sort(key=lambda item: item[1], reverse=True)
    return [email for email, score in found if score >= _MIN_AUTH_SCORE]


def _fetch_html(url: str) -> str:
    request = Request(
        url,
        headers={
            "User-Agent": _USER_AGENT,
            "Accept": "text/html,application/xhtml+xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "en-US,en;q=0.9",
        },
        method="GET",
    )
    with urlopen(request, timeout=_TIMEOUT_SEC) as response:
        content_type = (response.headers.get("Content-Type") or "").lower()
        if "html" not in content_type and "text/" not in content_type and content_type:
            return ""
        raw = response.read(_MAX_BYTES)
        charset = "utf-8"
        if "charset=" in content_type:
            charset = content_type.split("charset=", 1)[1].split(";")[0].strip() or "utf-8"
        try:
            return raw.decode(charset, errors="ignore")
        except LookupError:
            return raw.decode("utf-8", errors="ignore")


def _candidate_urls(website: str) -> list[str]:
    base = unwrap_website_url(website)
    if not base:
        return []
    if not base.startswith(("http://", "https://")):
        base = "https://" + base.lstrip("/")
    try:
        parts = urlparse(base)
    except ValueError:
        return [base]
    root = urlunparse((parts.scheme or "https", parts.netloc, "/", "", "", ""))
    # Contact pages first — more authentic than homepage footers/widgets.
    urls: list[str] = []
    for path in _CONTACT_PATHS:
        urls.append(urljoin(root, path.lstrip("/")))
    urls.append(base)
    if base.rstrip("/") != root.rstrip("/"):
        urls.append(root)
    seen: set[str] = set()
    unique: list[str] = []
    for url in urls:
        key = url.rstrip("/").lower()
        if key in seen:
            continue
        seen.add(key)
        unique.append(url)
    return unique


def find_email_from_website(website: str) -> str:
    """Best authentic, mail-routable email from the business website."""
    website = (website or "").strip()
    if not website:
        return ""
    site_domain = _site_domain(unwrap_website_url(website))
    for url in _candidate_urls(website):
        try:
            html = _fetch_html(url)
        except (HTTPError, URLError, TimeoutError, OSError, ValueError) as exc:
            logger.debug("Email fetch failed for %s: %s", url, exc)
            continue
        if not html:
            continue
        contact_page = _path_is_contact(url)
        emails = extract_emails_from_html(
            html, site_domain, from_contact_page=contact_page
        )
        for email in emails:
            if is_deliverable_email(email):
                logger.info("Email found on %s: %s", url, email)
                return email
            logger.debug("Skipping email failing format/MX: %s", email)
    return ""
