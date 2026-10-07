"""Load and validate scraper configuration from config.json."""

from __future__ import annotations

import csv
import json
import re
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any


SUPPORTED_COUNTRIES = ("US", "CA", "UK", "AU", "IE", "NL", "DK", "SE", "BE", "FI", "SG")

MAPS_BASE_URLS = {
    "US": "https://www.google.com/maps",
    "CA": "https://www.google.ca/maps",
    "UK": "https://www.google.co.uk/maps",
    "AU": "https://www.google.com.au/maps",
    "IE": "https://www.google.ie/maps",
    "NL": "https://www.google.nl/maps",
    "DK": "https://www.google.dk/maps",
    "SE": "https://www.google.se/maps",
    "BE": "https://www.google.be/maps",
    "FI": "https://www.google.fi/maps",
    "SG": "https://www.google.com.sg/maps",
}


@dataclass(frozen=True)
class FilterConfig:
    require_website: bool = True
    # Unrestricted until config.json sets real limits.
    min_reviews: int = 0
    max_reviews: int = 10_000_000
    min_rating: float = 0.0
    max_rating: float = 5.0
    require_phone: bool = True
    require_address: bool = True
    require_open: bool = True
    exclude_franchises: bool = True
    exclude_complex_web_needs: bool = True
    prefer_min_photos: int = 20
    recent_review_days: int = 90


@dataclass(frozen=True)
class ScraperRuntimeConfig:
    max_workers: int = 3
    max_results_per_search: int = 0
    headless: bool = False
    min_delay_seconds: float = 3.0
    max_delay_seconds: float = 8.0
    max_retries: int = 3
    navigation_timeout_ms: int = 45000
    slow_mo_ms: int = 50


@dataclass(frozen=True)
class OutputConfig:
    csv_path: str = "google_maps_leads.csv"
    xlsx_path: str = "google_maps_leads.xlsx"
    write_excel: bool = True
    email_template: str = (
        "Hi [Company Name],\n\n"
        "found your [business type] business in [city] through Google.\n\n"
        "We notice that you have already [X] reviews with [x]-star rating. Which is a strong sign "
        "for your business. However, with your local business presence you should improve your "
        "Google Business Profile, Google Review Removal with Management & build your website for "
        "consumer trust and potentially generate more calls from Google\n\n"
        "If you want, I can send you a free instant audit, what things need to be improve.\n\n"
        "Townloc Digital Marketing Agency"
    )


LOCATION_TIERS = ("small", "medium", "large")


@dataclass(frozen=True)
class AppConfig:
    keywords: list[str]
    country_keywords: dict[str, list[str]]
    countries: list[str]
    locations: dict[str, list[str]]
    location_tiers: dict[str, dict[str, list[str]]]
    location_tier_orders: dict[str, tuple[str, ...]]
    filters: FilterConfig
    country_filters: dict[str, FilterConfig]
    scraper: ScraperRuntimeConfig
    output: OutputConfig
    config_path: Path = field(repr=False, default=Path("config.json"))

    def filters_for(self, country: str) -> FilterConfig:
        key = (country or "").upper()
        return self.country_filters.get(key, self.filters)

    def keywords_for(self, country: str) -> list[str]:
        key = (country or "").upper()
        return list(self.country_keywords.get(key) or self.keywords)


class ConfigError(ValueError):
    """Raised when config.json is missing, malformed, or inconsistent."""


def _as_str_list(value: Any, field_name: str) -> list[str]:
    if not isinstance(value, list) or not value:
        raise ConfigError(f"'{field_name}' must be a non-empty list of strings.")
    cleaned = [str(item).strip() for item in value if str(item).strip()]
    if not cleaned:
        raise ConfigError(f"'{field_name}' must contain at least one non-empty value.")
    return cleaned


def _load_filters(raw: dict[str, Any]) -> FilterConfig:
    """Optional top-level defaults. Per-country filters live under country.<CC>.filters."""
    data = raw.get("filters")
    if data is None:
        data = {}
    if not isinstance(data, dict):
        raise ConfigError("'filters' must be an object.")
    min_reviews = int(data.get("min_reviews", 0))
    max_reviews = int(data.get("max_reviews", 10_000_000))
    if min_reviews < 0 or max_reviews < min_reviews:
        raise ConfigError("'filters.min_reviews' must be <= 'filters.max_reviews' and >= 0.")
    min_rating = float(data.get("min_rating", 0))
    max_rating = float(data.get("max_rating", 5))
    if min_rating < 0 or max_rating < min_rating:
        raise ConfigError("'filters.min_rating' must be <= 'filters.max_rating' and >= 0.")
    return FilterConfig(
        require_website=bool(data.get("require_website", True)),
        min_reviews=min_reviews,
        max_reviews=max_reviews,
        min_rating=min_rating,
        max_rating=max_rating,
        require_phone=bool(data.get("require_phone", True)),
        require_address=bool(data.get("require_address", False)),
        require_open=bool(data.get("require_open", True)),
        exclude_franchises=bool(data.get("exclude_franchises", True)),
        exclude_complex_web_needs=bool(data.get("exclude_complex_web_needs", False)),
        prefer_min_photos=max(0, int(data.get("prefer_min_photos", 20))),
        recent_review_days=max(1, int(data.get("recent_review_days", 90))),
    )


def _merge_filter_overrides(base: FilterConfig, overrides: dict[str, Any], label: str) -> FilterConfig:
    allowed = {
        "require_website",
        "min_reviews",
        "max_reviews",
        "min_rating",
        "max_rating",
        "require_phone",
        "require_address",
        "require_open",
        "exclude_franchises",
        "exclude_complex_web_needs",
        "prefer_min_photos",
        "recent_review_days",
    }
    unknown = [key for key in overrides if key not in allowed]
    if unknown:
        raise ConfigError(f"Unknown keys in {label}: {unknown}")

    updates: dict[str, Any] = {}
    if "require_website" in overrides:
        updates["require_website"] = bool(overrides["require_website"])
    if "min_reviews" in overrides:
        updates["min_reviews"] = int(overrides["min_reviews"])
    if "max_reviews" in overrides:
        updates["max_reviews"] = int(overrides["max_reviews"])
    if "min_rating" in overrides:
        updates["min_rating"] = float(overrides["min_rating"])
    if "max_rating" in overrides:
        updates["max_rating"] = float(overrides["max_rating"])
    if "require_phone" in overrides:
        updates["require_phone"] = bool(overrides["require_phone"])
    if "require_address" in overrides:
        updates["require_address"] = bool(overrides["require_address"])
    if "require_open" in overrides:
        updates["require_open"] = bool(overrides["require_open"])
    if "exclude_franchises" in overrides:
        updates["exclude_franchises"] = bool(overrides["exclude_franchises"])
    if "exclude_complex_web_needs" in overrides:
        updates["exclude_complex_web_needs"] = bool(overrides["exclude_complex_web_needs"])
    if "prefer_min_photos" in overrides:
        updates["prefer_min_photos"] = max(0, int(overrides["prefer_min_photos"]))
    if "recent_review_days" in overrides:
        updates["recent_review_days"] = max(1, int(overrides["recent_review_days"]))

    merged = replace(base, **updates)
    if merged.min_reviews < 0 or merged.max_reviews < merged.min_reviews:
        raise ConfigError(f"'{label}' review range is invalid.")
    if merged.min_rating < 0 or merged.max_rating < merged.min_rating:
        raise ConfigError(f"'{label}' rating range is invalid.")
    return merged


def _country_block(raw: dict[str, Any], country: str) -> dict[str, Any]:
    """Return nested country settings from `country` / `countries_config` if present."""
    for key in ("country", "countries_config"):
        block = raw.get(key)
        if not isinstance(block, dict):
            continue
        value = block.get(country) or block.get(country.lower())
        if isinstance(value, dict):
            return value
    return {}


def _normalize_tier_order(order_raw: Any, field_name: str) -> tuple[str, ...]:
    """Keep only listed tiers (order matters). Omitted tiers are skipped on purpose."""
    if not isinstance(order_raw, list) or not order_raw:
        raise ConfigError(f"'{field_name}' must be a non-empty list.")
    order = [str(item).strip().lower() for item in order_raw]
    unknown = [tier for tier in order if tier not in LOCATION_TIERS]
    if unknown:
        raise ConfigError(
            f"Unknown tiers in {field_name} {unknown}. Allowed: {', '.join(LOCATION_TIERS)}"
        )
    # Preserve first occurrence order; allow intentionally omitting tiers.
    seen: set[str] = set()
    cleaned: list[str] = []
    for tier in order:
        if tier not in seen:
            seen.add(tier)
            cleaned.append(tier)
    return tuple(cleaned)


def _load_tier_orders(raw: dict[str, Any], countries: list[str]) -> dict[str, tuple[str, ...]]:
    """Per-country tier order from nested country block or flat location_tier_order."""
    order_raw = raw.get("location_tier_order")
    default = LOCATION_TIERS
    result: dict[str, tuple[str, ...]] = {}

    for country in countries:
        nested = _country_block(raw, country)
        nested_order = nested.get("location_tier_order")
        if nested_order is not None:
            result[country] = _normalize_tier_order(
                nested_order, f"country.{country}.location_tier_order"
            )
            continue

        if isinstance(order_raw, dict):
            country_order = order_raw.get(country) or order_raw.get(country.lower())
            if country_order is None:
                result[country] = default
            else:
                result[country] = _normalize_tier_order(
                    country_order, f"location_tier_order.{country}"
                )
            continue

        if order_raw is None:
            result[country] = default
        else:
            result[country] = _normalize_tier_order(order_raw, "location_tier_order")

    return result


def _load_country_filters(
    raw: dict[str, Any],
    base: FilterConfig,
    countries: list[str],
) -> dict[str, FilterConfig]:
    result = {country: base for country in countries}
    overrides_raw = raw.get("country_filters") or {}
    if not isinstance(overrides_raw, dict):
        raise ConfigError("'country_filters' must be an object of country -> filter overrides.")

    # Flat country_filters (legacy).
    for key, value in overrides_raw.items():
        country = str(key).upper()
        if country not in SUPPORTED_COUNTRIES:
            raise ConfigError(
                f"Unsupported country in country_filters: {country}. "
                f"Allowed: {', '.join(SUPPORTED_COUNTRIES)}"
            )
        if not isinstance(value, dict):
            raise ConfigError(f"'country_filters.{country}' must be an object.")
        merged = _merge_filter_overrides(base, value, f"country_filters.{country}")
        result[country] = merged

    # Nested country.<CC>.filters wins when present.
    for country in list(result.keys()) + [
        c for c in SUPPORTED_COUNTRIES if c not in result
    ]:
        nested = _country_block(raw, country)
        nested_filters = nested.get("filters")
        if nested_filters is None:
            continue
        if not isinstance(nested_filters, dict):
            raise ConfigError(f"'country.{country}.filters' must be an object.")
        if country not in SUPPORTED_COUNTRIES:
            continue
        prior = result.get(country, base)
        result[country] = _merge_filter_overrides(
            prior, nested_filters, f"country.{country}.filters"
        )

    # Ensure active countries always have an entry.
    for country in countries:
        result.setdefault(country, base)
    return result


def _load_runtime(raw: dict[str, Any]) -> ScraperRuntimeConfig:
    data = raw.get("scraper", {})
    if not isinstance(data, dict):
        raise ConfigError("'scraper' must be an object.")
    min_delay = float(data.get("min_delay_seconds", 3))
    max_delay = float(data.get("max_delay_seconds", 8))
    if min_delay < 0 or max_delay < min_delay:
        raise ConfigError("'scraper.min_delay_seconds' must be <= max_delay_seconds and >= 0.")
    workers = int(data.get("max_workers", 3))
    if workers < 1:
        raise ConfigError("'scraper.max_workers' must be >= 1.")
    return ScraperRuntimeConfig(
        max_workers=workers,
        max_results_per_search=max(0, int(data.get("max_results_per_search", 0))),
        headless=bool(data.get("headless", False)),
        min_delay_seconds=min_delay,
        max_delay_seconds=max_delay,
        max_retries=max(1, int(data.get("max_retries", 3))),
        navigation_timeout_ms=max(5000, int(data.get("navigation_timeout_ms", 45000))),
        slow_mo_ms=max(0, int(data.get("slow_mo_ms", 50))),
    )


def _load_output(raw: dict[str, Any]) -> OutputConfig:
    data = raw.get("output", {})
    if not isinstance(data, dict):
        raise ConfigError("'output' must be an object.")
    template = data.get("email_template")
    if template is None:
        email_template = OutputConfig.email_template
    else:
        email_template = str(template).strip()
        if not email_template:
            raise ConfigError("'output.email_template' must be a non-empty string when set.")
    return OutputConfig(
        csv_path=str(data.get("csv_path", "google_maps_leads.csv")),
        xlsx_path=str(data.get("xlsx_path", "google_maps_leads.xlsx")),
        write_excel=bool(data.get("write_excel", True)),
        email_template=email_template,
    )


KEYWORDS_FILENAME = "keywords.json"
# These countries never search the English keywords; each keyword must have a local translation.
LOCAL_KEYWORD_COUNTRIES = ("NL", "DK", "SE", "FI", "BE")


def _load_keywords_file(base_dir: Path) -> list[str]:
    """Shared keywords for every country: a JSON list of strings in keywords.json."""
    path = base_dir / KEYWORDS_FILENAME
    if not path.exists():
        raise ConfigError(f"Keywords file not found: {path}")
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except json.JSONDecodeError as exc:
        raise ConfigError(f"Invalid JSON in {path}: {exc}") from exc
    if not isinstance(data, list):
        raise ConfigError(f"{path} must be a JSON list of strings.")
    keywords: list[str] = []
    seen: set[str] = set()
    for item in data:
        keyword = str(item).strip()
        if not keyword or keyword.casefold() in seen:
            continue
        seen.add(keyword.casefold())
        keywords.append(keyword)
    if not keywords:
        raise ConfigError(f"{path} must contain at least one keyword.")
    return keywords


def _load_local_keywords(
    base_dir: Path, keywords: list[str], countries: list[str]
) -> dict[str, list[str]]:
    """Local-language keywords for LOCAL_KEYWORD_COUNTRIES (English is never used there).

    keywords.<CC>.json is a JSON list in the same order as keywords.json.
    """
    result: dict[str, list[str]] = {}
    for country in countries:
        if country not in LOCAL_KEYWORD_COUNTRIES:
            continue
        path = base_dir / f"keywords.{country}.json"
        if not path.exists():
            raise ConfigError(f"Local keywords file not found: {path}")
        try:
            data = json.loads(path.read_text(encoding="utf-8-sig"))
        except json.JSONDecodeError as exc:
            raise ConfigError(f"Invalid JSON in {path}: {exc}") from exc
        if not isinstance(data, list):
            raise ConfigError(f"{path} must be a JSON list of strings.")
        local = [str(item).strip() for item in data]
        if len(local) != len(keywords) or not all(local):
            raise ConfigError(
                f"{path.name} has {len(local)} entries but {KEYWORDS_FILENAME} has "
                f"{len(keywords)}. Keep one translation per keyword, in the same order."
            )
        seen: set[str] = set()
        result[country] = [
            word for word in local if not (word.casefold() in seen or seen.add(word.casefold()))
        ]
    return result


def load_config(path: str | Path) -> AppConfig:
    config_path = Path(path).expanduser().resolve()
    if not config_path.exists():
        raise ConfigError(f"Config file not found: {config_path}")

    try:
        raw = json.loads(config_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ConfigError(f"Invalid JSON in {config_path}: {exc}") from exc

    if not isinstance(raw, dict):
        raise ConfigError("Config root must be a JSON object.")

    countries = [c.upper() for c in _as_str_list(raw.get("countries"), "countries")]
    unknown = [c for c in countries if c not in SUPPORTED_COUNTRIES]
    if unknown:
        raise ConfigError(
            f"Unsupported countries {unknown}. Allowed: {', '.join(SUPPORTED_COUNTRIES)}"
        )

    keywords = _load_keywords_file(config_path.parent)
    country_keywords = {country: list(keywords) for country in countries}
    country_keywords.update(_load_local_keywords(config_path.parent, keywords, countries))

    location_tiers = _load_location_tiers(raw, countries, config_path.parent)
    location_tier_orders = _load_tier_orders(raw, countries)
    locations = _flatten_locations(location_tiers, countries, location_tier_orders)
    filters = _load_filters(raw)
    country_filters = _load_country_filters(raw, filters, countries)

    return AppConfig(
        keywords=keywords,
        country_keywords=country_keywords,
        countries=countries,
        locations=locations,
        location_tiers=location_tiers,
        location_tier_orders=location_tier_orders,
        filters=filters,
        country_filters=country_filters,
        scraper=_load_runtime(raw),
        output=_load_output(raw),
        config_path=config_path,
    )


def _tier_from_population(
    population: int,
    *,
    small: tuple[int, int],
    medium: tuple[int, int],
    large_min: int,
) -> str:
    if population >= large_min:
        return "large"
    if medium[0] <= population <= medium[1]:
        return "medium"
    if small[0] <= population <= small[1]:
        return "small"
    # Between gaps (should not happen with contiguous rules) — nearest bucket.
    if population > medium[1]:
        return "large"
    if population > small[1]:
        return "medium"
    return "small"


def _parse_population_range(
    value: Any,
    label: str,
    *,
    open_ended: bool = False,
) -> tuple[int, int | None]:
    """Parse '5000-49999', '250000+', or [5000, 49999]."""
    if isinstance(value, (list, tuple)) and len(value) >= 1:
        low = int(str(value[0]).replace(",", "").strip())
        if open_ended or len(value) == 1 or value[1] in (None, "", "+"):
            return low, None
        high = int(str(value[1]).replace(",", "").strip())
        return low, high

    text = str(value or "").strip().replace(" ", "").replace(",", "")
    if not text:
        raise ConfigError(f"'{label}' must look like 5000-49999 or 250000+.")
    if text.endswith("+"):
        low = int(text[:-1])
        return low, None
    if "-" in text:
        left, right = text.split("-", 1)
        return int(left), int(right)
    if open_ended:
        return int(text), None
    raise ConfigError(f"'{label}' must look like 5000-49999 or 250000+.")


def _parse_tier_rules(
    rules: Any,
    label: str,
    *,
    defaults: tuple[tuple[int, int], tuple[int, int], int] | None = None,
) -> tuple[int, tuple[int, int], tuple[int, int], int]:
    """Return (min_population, small_range, medium_range, large_min)."""
    default_small = (5000, 49999)
    default_medium = (50000, 249999)
    default_large_min = 250000
    if defaults is not None:
        default_small, default_medium, default_large_min = defaults

    if rules is None:
        return default_small[0], default_small, default_medium, default_large_min
    if not isinstance(rules, dict):
        raise ConfigError(f"'{label}' must be an object.")

    # New clear form:
    #   "small": "5000-49999", "medium": "50000-249999", "large": "250000+"
    if "small" in rules or "medium" in rules or "large" in rules:
        small_lo, small_hi = _parse_population_range(
            rules.get("small", f"{default_small[0]}-{default_small[1]}"),
            f"{label}.small",
        )
        medium_lo, medium_hi = _parse_population_range(
            rules.get("medium", f"{default_medium[0]}-{default_medium[1]}"),
            f"{label}.medium",
        )
        large_min, _ = _parse_population_range(
            rules.get("large", f"{default_large_min}+"),
            f"{label}.large",
            open_ended=True,
        )
        if small_hi is None or medium_hi is None:
            raise ConfigError(f"'{label}.small/medium' need both ends, e.g. 5000-49999.")
        if not (small_lo <= small_hi < medium_lo <= medium_hi < large_min):
            raise ConfigError(
                f"'{label}' ranges must be in order: small then medium then large "
                f"(got small {small_lo}-{small_hi}, medium {medium_lo}-{medium_hi}, "
                f"large {large_min}+)."
            )
        return small_lo, (small_lo, small_hi), (medium_lo, medium_hi), large_min

    # Legacy form (still accepted).
    min_population = max(0, int(rules.get("min_population", default_small[0])))
    small_max = int(rules.get("small_max_population", default_small[1]))
    medium_max = int(rules.get("medium_max_population", default_medium[1]))
    large_min = int(rules.get("large_min_population", medium_max + 1))
    if "large_min_population" not in rules:
        large_min = medium_max + 1
    if small_max < min_population or medium_max < small_max or large_min <= medium_max:
        raise ConfigError(f"'{label}' legacy populations are invalid.")
    return (
        min_population,
        (min_population, small_max),
        (small_max + 1, medium_max),
        large_min,
    )


def _load_locations_csv(
    csv_path: Path,
    *,
    min_population: int = 5000,
    small: tuple[int, int] = (5000, 49999),
    medium: tuple[int, int] = (50000, 249999),
    large_min: int = 250000,
) -> dict[str, list[str]]:
    """Load city list from CSV.

    Accepted columns (any mix):
      - location  (e.g. "Waco, TX")
      - city + state
      - population (optional; used for tier + small-first order)
      - tier (optional: small|medium|large)
    """
    if not csv_path.exists():
        raise ConfigError(f"Location CSV not found: {csv_path}")

    tiers: dict[str, list[tuple[int, str]]] = {tier: [] for tier in LOCATION_TIERS}
    seen: set[str] = set()

    with csv_path.open("r", newline="", encoding="utf-8-sig") as handle:
        reader = csv.DictReader(handle)
        if not reader.fieldnames:
            raise ConfigError(f"Location CSV has no header row: {csv_path}")
        fields = {name.strip().lower(): name for name in reader.fieldnames if name}

        for index, row in enumerate(reader, start=2):
            location = ""
            if "location" in fields:
                location = (row.get(fields["location"]) or "").strip()
            if not location and "city" in fields and "state" in fields:
                city = (row.get(fields["city"]) or "").strip()
                state = (row.get(fields["state"]) or "").strip()
                if city and state:
                    location = f"{city}, {state}"
            if not location:
                continue
            # Hawaiian names often start with okina/' — strip for clean sheet/search labels.
            location = re.sub(r"^[\u02BB\u02BC\u2018\u2019\u2032'ʻʼ]+", "", location).strip()
            if not location:
                continue
            if location.casefold() in seen:
                continue
            seen.add(location.casefold())

            population = 0
            if "population" in fields:
                raw_pop = (row.get(fields["population"]) or "").replace(",", "").strip()
                try:
                    population = int(float(raw_pop)) if raw_pop else 0
                except ValueError as exc:
                    raise ConfigError(
                        f"Invalid population on line {index} in {csv_path}: {raw_pop}"
                    ) from exc

            if population < min_population:
                continue

            # Prefer live population cutoffs so per-country location_tier_rules apply.
            if population > 0:
                tier = _tier_from_population(
                    population,
                    small=small,
                    medium=medium,
                    large_min=large_min,
                )
            else:
                tier = ""
                if "tier" in fields:
                    tier = (row.get(fields["tier"]) or "").strip().lower()
                if tier not in LOCATION_TIERS:
                    continue

            tiers[tier].append((population, location))

    result: dict[str, list[str]] = {}
    total = 0
    for tier in LOCATION_TIERS:
        # Biggest cities first within each tier.
        ordered = sorted(
            tiers[tier],
            key=lambda item: (-item[0], item[1].casefold()),
        )
        result[tier] = [location for _, location in ordered]
        total += len(result[tier])
    if total == 0:
        raise ConfigError(f"Location CSV has no usable cities: {csv_path}")
    return result


def _load_location_tiers(
    raw: dict[str, Any],
    countries: list[str],
    config_dir: Path,
) -> dict[str, dict[str, list[str]]]:
    result: dict[str, dict[str, list[str]]] = {
        country: {tier: [] for tier in LOCATION_TIERS} for country in countries
    }
    total = 0

    files_raw = raw.get("location_files") or {}
    if files_raw and not isinstance(files_raw, dict):
        raise ConfigError("'location_files' must be an object of country -> csv path.")
    if not isinstance(files_raw, dict):
        files_raw = {}

    _, global_small, global_medium, global_large = _parse_tier_rules(
        raw.get("location_tier_rules"),
        "location_tier_rules",
    )
    global_defaults = (global_small, global_medium, global_large)

    for country in countries:
        nested = _country_block(raw, country)
        min_population, small, medium, large_min = _parse_tier_rules(
            nested.get("location_tier_rules"),
            f"country.{country}.location_tier_rules",
            defaults=global_defaults,
        )
        # Country block fully defines ranges; min is always small low.
        min_population = small[0]
        file_value = (
            nested.get("location_file")
            or files_raw.get(country)
            or files_raw.get(country.lower())
        )
        if file_value:
            csv_path = Path(str(file_value))
            if not csv_path.is_absolute():
                csv_path = (config_dir / csv_path).resolve()
            loaded = _load_locations_csv(
                csv_path,
                min_population=min_population,
                small=small,
                medium=medium,
                large_min=large_min,
            )
            result[country] = loaded
            total += sum(len(v) for v in loaded.values())

    tiers_raw = raw.get("location_tiers")
    if isinstance(tiers_raw, dict) and tiers_raw:
        for country in countries:
            nested = _country_block(raw, country)
            if (
                nested.get("location_file")
                or files_raw.get(country)
                or files_raw.get(country.lower())
            ):
                continue
            country_block = tiers_raw.get(country) or tiers_raw.get(country.lower()) or {}
            if not isinstance(country_block, dict):
                raise ConfigError(
                    f"'location_tiers.{country}' must be an object with small/medium/large lists."
                )
            for tier in LOCATION_TIERS:
                cities = country_block.get(tier) or []
                if cities:
                    result[country][tier] = _as_str_list(
                        cities, f"location_tiers.{country}.{tier}"
                    )
                    total += len(result[country][tier])

    locations_raw = raw.get("locations", {})
    if not isinstance(locations_raw, dict):
        locations_raw = {}
    for country in countries:
        if any(result[country][tier] for tier in LOCATION_TIERS):
            continue
        city_list = locations_raw.get(country) or locations_raw.get(country.lower())
        if city_list:
            result[country]["medium"] = _as_str_list(city_list, f"locations.{country}")
            total += len(result[country]["medium"])

    if total == 0:
        raise ConfigError(
            "No locations found. Provide country.*.location_file, location_files, "
            "location_tiers, or locations."
        )
    return result


def _flatten_locations(
    location_tiers: dict[str, dict[str, list[str]]],
    countries: list[str],
    tier_orders: dict[str, tuple[str, ...]] | None = None,
) -> dict[str, list[str]]:
    locations: dict[str, list[str]] = {}
    for country in countries:
        ordered: list[str] = []
        seen: set[str] = set()
        order = (tier_orders or {}).get(country) or LOCATION_TIERS
        for tier in order:
            for city in location_tiers.get(country, {}).get(tier, []):
                if city not in seen:
                    seen.add(city)
                    ordered.append(city)
        locations[country] = ordered
    return locations
