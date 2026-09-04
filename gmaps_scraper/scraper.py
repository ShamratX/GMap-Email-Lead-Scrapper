"""Multi-threaded Google Maps scraping orchestrator."""

from __future__ import annotations

import logging
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from typing import Any
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit

from playwright.sync_api import TimeoutError as PlaywrightTimeoutError, sync_playwright

from gmaps_scraper.browser import dismiss_consent, launch_browser, new_context, open_search
from gmaps_scraper.config import AppConfig, MAPS_BASE_URLS, LOCATION_TIERS
from gmaps_scraper.location_stats import LocationYieldTracker
from gmaps_scraper.delays import DelayRotator
from gmaps_scraper.exporter import LeadExporter, email_greeting
from gmaps_scraper.extractor import (
    _english_address,
    _normalize_phone,
    collect_listings,
    encode_query,
    extract_place,
)
from gmaps_scraper.filters import qualifies, score_lead
from gmaps_scraper.progress import ProgressTracker

logger = logging.getLogger("gmaps_scraper")


@dataclass(frozen=True)
class SearchJob:
    keyword: str
    country: str
    location: str
    tier: str = "medium"


def build_jobs(config: AppConfig) -> list[SearchJob]:
    """Build searches in each country's configured tier order."""
    jobs: list[SearchJob] = []
    for country in config.countries:
        order = config.location_tier_orders.get(country) or LOCATION_TIERS
        for tier in order:
            for location in config.location_tiers.get(country, {}).get(tier, []):
                for keyword in config.keywords:
                    jobs.append(
                        SearchJob(
                            keyword=keyword,
                            country=country,
                            location=location,
                            tier=tier,
                        )
                    )
    return jobs


def _absolute_maps_url(country: str, href: str) -> str:
    if href.startswith("http"):
        url = href
    else:
        url = urljoin(MAPS_BASE_URLS[country] + "/", href.lstrip("/"))
    return _force_english_maps_url(url, country)


def _force_english_maps_url(url: str, country: str) -> str:
    """Keep Maps UI/address labels in English (avoid local-language addresses)."""
    parts = urlsplit(url)
    query = dict(parse_qsl(parts.query, keep_blank_values=True))
    query["hl"] = "en"
    gl = {"US": "us", "CA": "ca", "UK": "uk"}.get((country or "").upper())
    if gl:
        query["gl"] = gl
    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(query), parts.fragment))


def _to_export_row(lead: dict[str, Any], job: SearchJob) -> dict[str, str]:
    rating = lead.get("star_rating")
    reviews = lead.get("review_count")
    rating_out = ""
    if rating is not None and rating != "":
        try:
            rating_out = str(float(rating))
        except (TypeError, ValueError):
            rating_out = str(rating)
    phone = str(lead.get("phone") or "").strip()
    if phone and not phone.startswith("+"):
        phone = _normalize_phone(phone, job.country)
    address = _english_address(lead.get("address") or "")
    return {
        "business_name": lead.get("business_name") or "",
        "phone": phone,
        "whatsapp": lead.get("whatsapp") or "Unknown",
        "address": address,
        "star_rating": rating_out,
        "review_count": "" if reviews is None else str(reviews),
        "keyword": job.keyword,
        "country": job.country,
        "search_location": job.location,
        "maps_url": lead.get("maps_url") or "",
        "lead_score": str(lead.get("lead_score") or 0),
        "priority": lead.get("priority") or "Low",
        "business_status": lead.get("business_status") or "",
        "email_template": email_greeting(lead.get("business_name") or ""),
    }


def _scrape_job(
    page,
    job: SearchJob,
    config: AppConfig,
    delay: DelayRotator,
    exporter: LeadExporter,
    progress: ProgressTracker,
) -> dict[str, int]:
    stats = {"inspected": 0, "qualified": 0, "skipped": 0, "errors": 0}
    query = encode_query(job.keyword, job.location)
    logger.info("Search start: %s | %s | %s", job.keyword, job.country, job.location)

    last_error: Exception | None = None
    for attempt in range(1, config.scraper.max_retries + 1):
        try:
            open_search(page, job.country, query)
            delay.sleep(marker="search_submit")
            last_error = None
            break
        except Exception as exc:
            last_error = exc
            logger.warning(
                "Search navigation failed (%s/%s) for %s in %s: %s",
                attempt,
                config.scraper.max_retries,
                job.keyword,
                job.location,
                exc,
            )
            delay.retry_backoff(attempt)

    if last_error:
        logger.error("Giving up on search %s / %s: %s", job.keyword, job.location, last_error)
        stats["errors"] += 1
        return stats

    listing_cards = collect_listings(page, config.scraper.max_results_per_search, delay)
    logger.info(
        "Collected %s feed cards for %s in %s",
        len(listing_cards),
        job.keyword,
        job.location,
    )

    job_filters = config.filters_for(job.country)
    min_reviews = job_filters.min_reviews
    max_reviews = job_filters.max_reviews
    min_rating = job_filters.min_rating
    max_rating = job_filters.max_rating

    for card in listing_cards:
        url = _absolute_maps_url(job.country, card["url"])
        reviews = card.get("review_count")
        rating = card.get("rating")
        if job_filters.require_no_website and card.get("has_website"):
            progress.mark_listing_done(job.keyword, job.country, job.location, url)
            stats["skipped"] += 1
            logger.info("Feed skip: Website icon on card (no open)")
            continue
        # Do not skip when review_count is missing on the feed card — open and re-check.
        # Many good leads only show "(N)" reliably after the place panel loads.
        if reviews is not None and (reviews < min_reviews or reviews > max_reviews):
            progress.mark_listing_done(job.keyword, job.country, job.location, url)
            stats["skipped"] += 1
            logger.info(
                "Feed skip: %s reviews (need %s-%s)",
                reviews,
                min_reviews,
                max_reviews,
            )
            continue
        if rating is not None and (rating < min_rating or rating > max_rating):
            progress.mark_listing_done(job.keyword, job.country, job.location, url)
            stats["skipped"] += 1
            logger.info(
                "Feed skip: rating %s (need %s-%s)",
                rating,
                min_rating,
                max_rating,
            )
            continue
        if progress.is_listing_done(job.keyword, job.country, job.location, url):
            stats["skipped"] += 1
            logger.debug("Resume skip (already checked): %s", url)
            continue
        if not exporter.claim_listing(url):
            progress.mark_listing_done(job.keyword, job.country, job.location, url)
            stats["skipped"] += 1
            logger.debug("Duplicate listing skipped: %s", url)
            continue
        extracted = None
        for attempt in range(1, config.scraper.max_retries + 1):
            try:
                page.goto(url, wait_until="domcontentloaded")
                dismiss_consent(page)
                extracted = extract_place(page, job.country)
                delay.sleep(marker="open_listing")
                break
            except PlaywrightTimeoutError as exc:
                logger.warning("Timeout opening listing (attempt %s): %s", attempt, url)
                delay.retry_backoff(attempt)
                extracted = None
                last_error = exc
            except Exception as exc:
                logger.warning("Listing extract failed (attempt %s) %s: %s", attempt, url, exc)
                delay.retry_backoff(attempt)
                extracted = None

        if not extracted:
            stats["errors"] += 1
            continue

        progress.mark_listing_done(job.keyword, job.country, job.location, url)
        stats["inspected"] += 1
        extracted["keyword"] = job.keyword
        extracted["country"] = job.country
        extracted["search_location"] = job.location
        # Feed card often has the review count even when the place panel parser misses it.
        if extracted.get("review_count") is None and card.get("review_count") is not None:
            extracted["review_count"] = card.get("review_count")
        if extracted.get("star_rating") is None and card.get("rating") is not None:
            extracted["star_rating"] = card.get("rating")
        accepted, reason = qualifies(extracted, job_filters)
        if not accepted:
            stats["skipped"] += 1
            logger.info(
                "Skipped %s (%s)",
                extracted.get("business_name"),
                reason,
            )
            continue

        score, priority = score_lead(extracted, job_filters)
        extracted["lead_score"] = score
        extracted["priority"] = priority
        row = _to_export_row(extracted, job)
        if exporter.append(row):
            stats["qualified"] += 1
            logger.info(
                "Lead [%s/%s]: %s | %s | %s reviews",
                row["priority"],
                row["lead_score"],
                row["business_name"],
                row["phone"],
                row["review_count"],
            )
        else:
            stats["skipped"] += 1
            logger.debug("Duplicate skipped: %s", row["business_name"])

    if stats["errors"] == 0:
        progress.mark_job_done(job.keyword, job.country, job.location)
    else:
        logger.warning(
            "Search incomplete (%s errors), will resume later: %s | %s",
            stats["errors"],
            job.keyword,
            job.location,
        )
    return stats


def _worker(
    jobs: list[SearchJob],
    config: AppConfig,
    exporter: LeadExporter,
    progress: ProgressTracker,
    yields: LocationYieldTracker,
) -> dict[str, int]:
    totals = {"inspected": 0, "qualified": 0, "skipped": 0, "errors": 0}
    delay = DelayRotator(config.scraper.min_delay_seconds, config.scraper.max_delay_seconds)

    with sync_playwright() as playwright:
        try:
            browser = launch_browser(
                playwright,
                headless=config.scraper.headless,
                slow_mo_ms=config.scraper.slow_mo_ms,
            )
        except Exception as exc:
            message = str(exc).lower()
            if "executable doesn't exist" in message or "playwright install" in message:
                raise RuntimeError(
                    "Playwright Chromium is not installed. Run: python -m playwright install chromium"
                ) from exc
            raise

        context = None
        page = None
        current_country = None
        try:
            for job in jobs:
                if job.country != current_country:
                    if context is not None:
                        context.close()
                    current_country = job.country
                    context = new_context(
                        browser, config.scraper.navigation_timeout_ms, job.country
                    )
                    page = context.new_page()
                if page is None:
                    raise RuntimeError("Browser page was not initialized.")
                try:
                    stats = _scrape_job(page, job, config, delay, exporter, progress)
                    yields.record(
                        job.country,
                        job.location,
                        job.tier,
                        job.keyword,
                        stats["qualified"],
                    )
                    for key, value in stats.items():
                        totals[key] += value
                except Exception:
                    logger.exception("Job crashed: %s", job)
                    totals["errors"] += 1
        finally:
            if context is not None:
                context.close()
            browser.close()
    return totals


def _chunk_by_location(jobs: list[SearchJob], worker_count: int) -> list[list[SearchJob]]:
    """Keep every keyword for a city on the same worker so a city finishes before the next."""
    groups: list[list[SearchJob]] = []
    for job in jobs:
        if (
            not groups
            or groups[-1][0].country != job.country
            or groups[-1][0].location != job.location
        ):
            groups.append([job])
        else:
            groups[-1].append(job)
    worker_count = min(worker_count, len(groups)) or 1
    buckets: list[list[SearchJob]] = [[] for _ in range(worker_count)]
    for index, group in enumerate(groups):
        buckets[index % worker_count].extend(group)
    return [bucket for bucket in buckets if bucket]


def _run_job_batch(
    jobs: list[SearchJob],
    config: AppConfig,
    exporter: LeadExporter,
    progress: ProgressTracker,
    yields: LocationYieldTracker,
) -> dict[str, int]:
    combined = {"inspected": 0, "qualified": 0, "skipped": 0, "errors": 0}
    if not jobs:
        return combined
    chunks = _chunk_by_location(jobs, config.scraper.max_workers)
    logger.info("Dispatching %s jobs across %s workers", len(jobs), len(chunks))
    with ThreadPoolExecutor(max_workers=len(chunks), thread_name_prefix="gmaps") as pool:
        futures = [
            pool.submit(_worker, chunk, config, exporter, progress, yields) for chunk in chunks
        ]
        for future in as_completed(futures):
            stats = future.result()
            for key, value in stats.items():
                combined[key] += value
    return combined


def run_scraper(config: AppConfig, exporter: LeadExporter) -> dict[str, int]:
    jobs = build_jobs(config)
    if not jobs:
        raise RuntimeError("No search jobs generated. Check keywords, countries, and locations.")

    progress = ProgressTracker()
    yields = LocationYieldTracker()
    pending = [
        job
        for job in jobs
        if not progress.is_job_done(job.keyword, job.country, job.location)
    ]
    skipped_done = len(jobs) - len(pending)
    if skipped_done:
        logger.info("Resume: skipping %s finished searches, %s remaining", skipped_done, len(pending))
    if not pending:
        logger.info("All searches already finished. Nothing to do.")
        exporter.finalize_excel()
        return {"inspected": 0, "qualified": 0, "skipped": 0, "errors": 0}

    combined = {"inspected": 0, "qualified": 0, "skipped": 0, "errors": 0}
    for country in config.countries:
        order = config.location_tier_orders.get(country) or LOCATION_TIERS
        for tier in order:
            tier_jobs = [
                job
                for job in pending
                if job.country == country and job.tier == tier
            ]
            if not tier_jobs:
                continue
            keyword_order = {name: index for index, name in enumerate(config.keywords)}
            tier_jobs.sort(
                key=lambda job: (
                    -yields.qualified_count(job.country, job.location),
                    job.location,
                    keyword_order.get(job.keyword, len(keyword_order)),
                )
            )
            logger.info(
                "=== %s %s cities (%s searches) ===",
                country,
                tier.upper(),
                len(tier_jobs),
            )
            stats = _run_job_batch(tier_jobs, config, exporter, progress, yields)
            for key, value in stats.items():
                combined[key] += value
            seen: set[tuple[str, str]] = set()
            for job in tier_jobs:
                pair = (job.country, job.location)
                if pair in seen:
                    continue
                seen.add(pair)
                yields.log_location_complete(
                    job.country,
                    job.location,
                    tier,
                    len(config.keywords),
                )

    ranked = yields.ranked_summary()
    if ranked:
        logger.info("Location yield ranking (qualified leads):")
        for row in ranked[:15]:
            logger.info(
                "  %s | %s (%s): %s leads",
                row.get("country"),
                row.get("location"),
                row.get("tier"),
                row.get("qualified_leads"),
            )

    exporter.finalize_excel()
    return combined
