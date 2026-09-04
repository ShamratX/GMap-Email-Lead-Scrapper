"""Load and validate scraper configuration from config.json."""

from __future__ import annotations

import csv
import json
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any


SUPPORTED_COUNTRIES = ("US", "CA", "UK")

MAPS_BASE_URLS = {
    "US": "https://www.google.com/maps",
    "CA": "https://www.google.ca/maps",
    "UK": "https://www.google.co.uk/maps",
}


@dataclass(frozen=True)
class FilterConfig:
    require_no_website: bool = True
    min_reviews: int = 50
    max_reviews: int = 300
    min_rating: float = 4.5
    max_rating: float = 4.9
    require_phone: bool = True
    require_address: bool = True
    require_open: bool = True
    exclude_franchises: bool = True
    exclude_complex_web_needs: bool = True
    prefer_min_photos: int = 20
    prefer_review_max: int = 300
    prefer_min_rating: float = 4.5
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


LOCATION_TIERS = ("small", "medium", "large")


@dataclass(frozen=True)
class AppConfig:
    keywords: list[str]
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
    data = raw.get("filters", {})
    if not isinstance(data, dict):
        raise ConfigError("'filters' must be an object.")
    min_reviews = int(data.get("min_reviews", 50))
    max_reviews = int(data.get("max_reviews", 300))
    if min_reviews < 0 or max_reviews < min_reviews:
        raise ConfigError("'filters.min_reviews' must be <= 'filters.max_reviews' and >= 0.")
    min_rating = float(data.get("min_rating", 4.5))
    max_rating = float(data.get("max_rating", 4.9))
    if min_rating < 0 or max_rating < min_rating:
        raise ConfigError("'filters.min_rating' must be <= 'filters.max_rating' and >= 0.")
    return FilterConfig(
        require_no_website=bool(data.get("require_no_website", True)),
        min_reviews=min_reviews,
        max_reviews=max_reviews,
        min_rating=min_rating,
        max_rating=max_rating,
        require_phone=bool(data.get("require_phone", True)),
        require_address=bool(data.get("require_address", True)),
        require_open=bool(data.get("require_open", True)),
        exclude_franchises=bool(data.get("exclude_franchises", True)),
        exclude_complex_web_needs=bool(data.get("exclude_complex_web_needs", True)),
        prefer_min_photos=max(0, int(data.get("prefer_min_photos", 20))),
        prefer_review_max=int(data.get("prefer_review_max", 300)),
        prefer_min_rating=float(data.get("prefer_min_rating", 4.5)),
        recent_review_days=max(1, int(data.get("recent_review_days", 90))),
    )


def _merge_filter_overrides(base: FilterConfig, overrides: dict[str, Any], label: str) -> FilterConfig:
    allowed = {
        "require_no_website",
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
        "prefer_review_max",
        "prefer_min_rating",
        "recent_review_days",
    }
    unknown = [key for key in overrides if key not in allowed]
    if unknown:
        raise ConfigError(f"Unknown keys in {label}: {unknown}")

    updates: dict[str, Any] = {}
    if "require_no_website" in overrides:
        updates["require_no_website"] = bool(overrides["require_no_website"])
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
    if "prefer_review_max" in overrides:
        updates["prefer_review_max"] = int(overrides["prefer_review_max"])
    if "prefer_min_rating" in overrides:
        updates["prefer_min_rating"] = float(overrides["prefer_min_rating"])
    if "recent_review_days" in overrides:
        updates["recent_review_days"] = max(1, int(overrides["recent_review_days"]))

    merged = replace(base, **updates)
    if merged.min_reviews < 0 or merged.max_reviews < merged.min_reviews:
        raise ConfigError(f"'{label}' review range is invalid.")
    if merged.min_rating < 0 or merged.max_rating < merged.min_rating:
        raise ConfigError(f"'{label}' rating range is invalid.")
    return merged


def _load_country_filters(
    raw: dict[str, Any],
    base: FilterConfig,
    countries: list[str],
) -> dict[str, FilterConfig]:
    result = {country: base for country in countries}
    overrides_raw = raw.get("country_filters") or {}
    if not isinstance(overrides_raw, dict):
        raise ConfigError("'country_filters' must be an object of country -> filter overrides.")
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
        if country in result:
            result[country] = merged
        else:
            # Keep unused overrides available if country is added later in-session.
            result[country] = merged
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
    return OutputConfig(
        csv_path=str(data.get("csv_path", "google_maps_leads.csv")),
        xlsx_path=str(data.get("xlsx_path", "google_maps_leads.xlsx")),
        write_excel=bool(data.get("write_excel", True)),
    )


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

    keywords = _as_str_list(raw.get("keywords"), "keywords")
    countries = [c.upper() for c in _as_str_list(raw.get("countries"), "countries")]
    unknown = [c for c in countries if c not in SUPPORTED_COUNTRIES]
    if unknown:
        raise ConfigError(
            f"Unsupported countries {unknown}. Allowed: {', '.join(SUPPORTED_COUNTRIES)}"
        )

    location_tiers = _load_location_tiers(raw, countries, config_path.parent)
    location_tier_orders = _load_tier_orders(raw, countries)
    locations = _flatten_locations(location_tiers, countries, location_tier_orders)
    filters = _load_filters(raw)
    country_filters = _load_country_filters(raw, filters, countries)

    return AppConfig(
        keywords=keywords,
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


def _normalize_tier_order(order_raw: Any, field_name: str) -> tuple[str, ...]:
    if not isinstance(order_raw, list) or not order_raw:
        raise ConfigError(f"'{field_name}' must be a non-empty list.")
    order = [str(item).strip().lower() for item in order_raw]
    unknown = [tier for tier in order if tier not in LOCATION_TIERS]
    if unknown:
        raise ConfigError(
            f"Unknown tiers in {field_name} {unknown}. Allowed: {', '.join(LOCATION_TIERS)}"
        )
    missing = [tier for tier in LOCATION_TIERS if tier not in order]
    if missing:
        order.extend(missing)
    return tuple(order)


def _load_tier_orders(raw: dict[str, Any], countries: list[str]) -> dict[str, tuple[str, ...]]:
    """Per-country tier order. Accepts a global list or a country->list object."""
    order_raw = raw.get("location_tier_order")
    default = LOCATION_TIERS
    result: dict[str, tuple[str, ...]] = {}

    if isinstance(order_raw, dict):
        for country in countries:
            country_order = order_raw.get(country) or order_raw.get(country.lower())
            if country_order is None:
                result[country] = default
            else:
                result[country] = _normalize_tier_order(
                    country_order, f"location_tier_order.{country}"
                )
        return result

    if order_raw is None:
        shared = default
    else:
        shared = _normalize_tier_order(order_raw, "location_tier_order")
    return {country: shared for country in countries}


def _tier_from_population(population: int, small_max: int, medium_max: int) -> str:
    if population >= medium_max + 1:
        return "large"
    if population >= small_max + 1:
        return "medium"
    return "small"


def _load_locations_csv(
    csv_path: Path,
    *,
    min_population: int = 0,
    small_max: int = 49999,
    medium_max: int = 249999,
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

            tier = ""
            if "tier" in fields:
                tier = (row.get(fields["tier"]) or "").strip().lower()
            if tier not in LOCATION_TIERS:
                tier = _tier_from_population(population, small_max, medium_max)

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
    if not isinstance(files_raw, dict):
        raise ConfigError("'location_files' must be an object of country -> csv path.")

    tier_rules = raw.get("location_tier_rules") or {}
    if not isinstance(tier_rules, dict):
        raise ConfigError("'location_tier_rules' must be an object.")
    min_population = max(0, int(tier_rules.get("min_population", 0)))
    small_max = int(tier_rules.get("small_max_population", 49999))
    medium_max = int(tier_rules.get("medium_max_population", 249999))
    if small_max < 0 or medium_max < small_max:
        raise ConfigError("'location_tier_rules' populations are invalid.")

    for country in countries:
        file_value = files_raw.get(country) or files_raw.get(country.lower())
        if file_value:
            csv_path = Path(str(file_value))
            if not csv_path.is_absolute():
                csv_path = (config_dir / csv_path).resolve()
            loaded = _load_locations_csv(
                csv_path,
                min_population=min_population,
                small_max=small_max,
                medium_max=medium_max,
            )
            result[country] = loaded
            total += sum(len(v) for v in loaded.values())

    tiers_raw = raw.get("location_tiers")
    if isinstance(tiers_raw, dict) and tiers_raw:
        for country in countries:
            if files_raw.get(country) or files_raw.get(country.lower()):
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
            "No locations found. Provide location_files, location_tiers, or locations."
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
