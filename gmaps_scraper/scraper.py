"""Multi-threaded Google Maps scraping orchestrator."""

from __future__ import annotations

import logging
import re
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from typing import Any
from urllib.parse import parse_qsl, urlencode, urljoin, urlparse, urlsplit, urlunsplit

from playwright.sync_api import TimeoutError as PlaywrightTimeoutError, sync_playwright

from gmaps_scraper.browser import dismiss_consent, launch_browser, new_context, open_search
from gmaps_scraper.config import AppConfig, MAPS_BASE_URLS, LOCATION_TIERS
from gmaps_scraper.location_stats import LocationYieldTracker
from gmaps_scraper.delays import DelayRotator
from gmaps_scraper.email_finder import (
    find_email_from_website,
    is_deliverable_email,
    unwrap_website_url,
)
from gmaps_scraper.exporter import LeadExporter, clean_place_label, fill_email_template
from gmaps_scraper.web_search import find_websites_for_business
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


@dataclass(frozen=True)
class JobWindow:
    """Optional start/stop anchors for a run (does not edit config)."""

    start_from: str = ""
    stop_at: str = ""


def build_jobs(config: AppConfig) -> list[SearchJob]:
    """Build searches in each country's configured tier order."""
    jobs: list[SearchJob] = []
    for country in config.countries:
        order = config.location_tier_orders.get(country) or LOCATION_TIERS
        keywords = config.keywords_for(country)
        for tier in order:
            for location in config.location_tiers.get(country, {}).get(tier, []):
                for keyword in keywords:
                    jobs.append(
                        SearchJob(
                            keyword=keyword,
                            country=country,
                            location=location,
                            tier=tier,
                        )
                    )
    return jobs


def _norm_anchor(value: str) -> str:
    return re.sub(r"\s+", " ", (value or "").strip().casefold())


def _parse_anchor(value: str) -> tuple[str, str]:
    """Return (keyword, location). Supports 'Keyword @ City, ST'."""
    text = (value or "").strip()
    if not text:
        return "", ""
    if "@" in text:
        left, right = text.split("@", 1)
        return left.strip(), right.strip()
    return "", ""


def _location_matches(job_location: str, needle: str) -> bool:
    hay = _norm_anchor(job_location)
    pin = _norm_anchor(needle)
    if not pin:
        return True
    return pin == hay or hay.startswith(pin) or pin in hay


def _resolve_anchor_token(token: str, jobs: list[SearchJob]) -> tuple[str, str]:
    """Decide whether a bare token is a keyword, location, or keyword @ location."""
    text = (token or "").strip()
    if not text:
        return "", ""
    if "@" in text:
        return _parse_anchor(text)

    needle = _norm_anchor(text)
    keywords = {_norm_anchor(job.keyword) for job in jobs}
    if needle in keywords:
        return text, ""

    for job in jobs:
        if _location_matches(job.location, text):
            return "", text
    raise ValueError(
        f"Could not match start/stop anchor {token!r} to a keyword or location in this run."
    )


def _job_matches_resolved(job: SearchJob, keyword: str, location: str) -> bool:
    if keyword and _norm_anchor(job.keyword) != _norm_anchor(keyword):
        return False
    if location and not _location_matches(job.location, location):
        return False
    return bool(keyword or location)


def apply_job_window(jobs: list[SearchJob], window: JobWindow | None) -> list[SearchJob]:
    """Slice jobs from --start-from through --stop-at (inclusive)."""
    if not window or (not window.start_from and not window.stop_at):
        return jobs
    if not jobs:
        return jobs

    start_kw, start_loc = ("", "")
    stop_kw, stop_loc = ("", "")
    if window.start_from:
        start_kw, start_loc = _resolve_anchor_token(window.start_from, jobs)
    if window.stop_at:
        stop_kw, stop_loc = _resolve_anchor_token(window.stop_at, jobs)

    # Location-only window: keep cities between the two places in schedule order.
    if (start_loc or stop_loc) and not start_kw and not stop_kw:
        loc_order: list[str] = []
        seen_locs: set[str] = set()
        for job in jobs:
            key = _norm_anchor(job.location)
            if key in seen_locs:
                continue
            seen_locs.add(key)
            loc_order.append(job.location)

        def _loc_index(needle: str) -> int:
            for i, location in enumerate(loc_order):
                if _location_matches(location, needle):
                    return i
            return -1

        start_i = 0
        if start_loc:
            start_i = _loc_index(start_loc)
            if start_i < 0:
                raise ValueError(f"No job matches --start-from {window.start_from!r}")
        stop_i = len(loc_order) - 1
        if stop_loc:
            stop_i = _loc_index(stop_loc)
            if stop_i < 0:
                raise ValueError(f"No job matches --stop-at {window.stop_at!r}")
        if stop_i < start_i:
            start_i, stop_i = stop_i, start_i
        allowed = {_norm_anchor(loc) for loc in loc_order[start_i : stop_i + 1]}
        return [job for job in jobs if _norm_anchor(job.location) in allowed]

    start_idx = 0
    if window.start_from:
        start_idx = next(
            (
                i
                for i, job in enumerate(jobs)
                if _job_matches_resolved(job, start_kw, start_loc)
            ),
            -1,
        )
        if start_idx < 0:
            raise ValueError(f"No job matches --start-from {window.start_from!r}")

    stop_idx = len(jobs) - 1
    if window.stop_at:
        matches = [
            i
            for i, job in enumerate(jobs)
            if i >= start_idx and _job_matches_resolved(job, stop_kw, stop_loc)
        ]
        if not matches:
            raise ValueError(
                f"No job matches --stop-at {window.stop_at!r} after the start point"
            )
        stop_idx = matches[-1]

    if stop_idx < start_idx:
        raise ValueError("--stop-at is before --start-from for this job list")
    return jobs[start_idx : stop_idx + 1]


def format_job(job: SearchJob) -> str:
    return f"[{job.tier}] {job.keyword} | {job.country} | {job.location}"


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
    gl = {
        "US": "us",
        "CA": "ca",
        "UK": "uk",
        "AU": "au",
    }.get((country or "").upper())
    if gl:
        query["gl"] = gl
    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(query), parts.fragment))


def _website_host(url: str) -> str:
    try:
        host = (urlparse(unwrap_website_url(url)).netloc or "").lower()
    except ValueError:
        return ""
    if host.startswith("www."):
        host = host[4:]
    return host


def _to_export_row(
    lead: dict[str, Any],
    job: SearchJob,
    email_template: str = "",
    email_template_2: str = "",
) -> dict[str, str]:
    rating = lead.get("star_rating")
    reviews = lead.get("review_count")
    rating_out = ""
    if rating is not None and rating != "":
        try:
            rating_out = str(float(rating))
        except (TypeError, ValueError):
            rating_out = str(rating)
    phone = str(lead.get("phone") or "").strip()
    if phone:
        phone = _normalize_phone(phone, job.country)
    address = _english_address(lead.get("address") or "")
    row = {
        "business_name": lead.get("business_name") or "",
        "phone": phone,
        "whatsapp": lead.get("whatsapp") or "Unknown",
        "website": (lead.get("website") or "").strip(),
        "email": (lead.get("email") or "").strip(),
        "address": address,
        "star_rating": rating_out,
        "review_count": "" if reviews is None else str(reviews),
        "keyword": job.keyword,
        "country": job.country,
        "search_location": clean_place_label(job.location),
        "maps_url": lead.get("maps_url") or "",
        "business_status": lead.get("business_status") or "",
    }
    row["email_template"] = fill_email_template(email_template, row)
    row["email_template_2"] = fill_email_template(email_template_2, row)
    return row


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
    already_checked = progress.visited_count(job.keyword, job.country, job.location)
    logger.info(
        "Collected %s feed cards for %s in %s",
        len(listing_cards),
        job.keyword,
        job.location,
    )
    if already_checked:
        logger.info(
            "Resume: %s listings already checked in this search — skipping them, continuing the rest",
            already_checked,
        )

    job_filters = config.filters_for(job.country)
    min_reviews = job_filters.min_reviews
    max_reviews = job_filters.max_reviews
    min_rating = job_filters.min_rating
    max_rating = job_filters.max_rating
    resume_skips = 0

    for card in listing_cards:
        url = _absolute_maps_url(job.country, card["url"])
        reviews = card.get("review_count")
        rating = card.get("rating")
        # Do not skip on missing feed website icon — detail page or name search
        # may still yield a real website + email.
        # Skip without opening when rating/reviews are missing or out of range on the card.
        if reviews is None:
            progress.mark_listing_done(job.keyword, job.country, job.location, url)
            stats["skipped"] += 1
            logger.info("Feed skip: reviews missing on card (no open)")
            continue
        if reviews < min_reviews or reviews > max_reviews:
            progress.mark_listing_done(job.keyword, job.country, job.location, url)
            stats["skipped"] += 1
            logger.info(
                "Feed skip: %s reviews (need %s-%s)",
                reviews,
                min_reviews,
                max_reviews,
            )
            continue
        if rating is None:
            progress.mark_listing_done(job.keyword, job.country, job.location, url)
            stats["skipped"] += 1
            logger.info("Feed skip: rating missing on card (no open)")
            continue
        if rating < min_rating or rating > max_rating:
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
            resume_skips += 1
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

        stats["inspected"] += 1
        extracted["keyword"] = job.keyword
        extracted["country"] = job.country
        extracted["search_location"] = job.location
        # Feed card often has the review count even when the place panel parser misses it.
        if extracted.get("review_count") is None and card.get("review_count") is not None:
            extracted["review_count"] = card.get("review_count")
        if extracted.get("star_rating") is None and card.get("rating") is not None:
            extracted["star_rating"] = card.get("rating")

        try:
            website = unwrap_website_url(extracted.get("website") or "")
            extracted["website"] = website
            maps_website = website
            email = (extracted.get("email") or "").strip()
            if email and not is_deliverable_email(email):
                logger.info(
                    "Maps email failed MX/format (%s): %s",
                    extracted.get("business_name"),
                    email,
                )
                email = ""
                extracted["email"] = ""

            if website and not email:
                email = find_email_from_website(website)
                extracted["email"] = email

            # Name search when Maps has no site, or Maps site had no usable email.
            if not email:
                city = clean_place_label(job.location)
                name = (extracted.get("business_name") or "").strip()
                maps_host = _website_host(maps_website)
                for candidate in find_websites_for_business(name, city):
                    if maps_host and _website_host(candidate) == maps_host:
                        continue
                    found = find_email_from_website(candidate)
                    if found:
                        website = candidate
                        email = found
                        extracted["website"] = website
                        extracted["email"] = email
                        logger.info(
                            "Website+email via search: %s -> %s | %s",
                            name,
                            website,
                            email,
                        )
                        break
        except Exception as exc:
            logger.warning(
                "Website/email resolve failed for %s: %s",
                extracted.get("business_name") or url,
                exc,
            )
            stats["errors"] += 1
            continue

        # Mark done only after a completed resolve attempt (not on transient errors above).
        progress.mark_listing_done(job.keyword, job.country, job.location, url)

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
        email = (extracted.get("email") or "").strip()
        if email and not is_deliverable_email(email):
            logger.info(
                "Skipped %s (email_failed_mx_or_format: %s)",
                extracted.get("business_name"),
                email,
            )
            extracted["email"] = ""
            email = ""
        if not email:
            stats["skipped"] += 1
            logger.info(
                "Skipped %s (missing_email)",
                extracted.get("business_name"),
            )
            continue
        row = _to_export_row(
            extracted,
            job,
            config.output.email_template,
            config.output.email_template_2,
        )
        if exporter.append(row):
            stats["qualified"] += 1
            logger.info(
                "Lead [%s/%s]: %s | %s | %s reviews",
                priority,
                score,
                row["business_name"],
                row["phone"],
                row["review_count"],
            )
        else:
            stats["skipped"] += 1
            logger.debug("Duplicate skipped: %s", row["business_name"])

    if resume_skips:
        logger.info(
            "Resume complete for this search: skipped %s already-checked listings",
            resume_skips,
        )
    if stats["errors"] == 0:
        progress.mark_job_done(job.keyword, job.country, job.location)
    else:
        logger.warning(
            "Search incomplete (%s errors), will resume later: %s | %s",
            stats["errors"],
            job.keyword,
            job.location,
        )
        progress.flush()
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


def run_scraper(
    config: AppConfig,
    exporter: LeadExporter,
    jobs: list[SearchJob] | None = None,
    window: JobWindow | None = None,
) -> dict[str, int]:
    jobs = list(jobs if jobs is not None else build_jobs(config))
    if window and (window.start_from or window.stop_at):
        jobs = apply_job_window(jobs, window)
        logger.info(
            "Job window: %s job(s) from %s -> %s",
            len(jobs),
            format_job(jobs[0]) if jobs else "(none)",
            format_job(jobs[-1]) if jobs else "(none)",
        )
    if not jobs:
        raise RuntimeError("No search jobs generated. Check keywords, countries, locations, and start/stop anchors.")

    progress = ProgressTracker()
    yields = LocationYieldTracker()
    try:
        pending = [
            job
            for job in jobs
            if not progress.is_job_done(job.keyword, job.country, job.location)
        ]
        skipped_done = len(jobs) - len(pending)
        if skipped_done:
            logger.info("Resume: skipping %s finished searches, %s remaining", skipped_done, len(pending))
        if pending:
            logger.info("Next search: %s", format_job(pending[0]))
            in_progress = progress.visited_count(
                pending[0].keyword, pending[0].country, pending[0].location
            )
            if in_progress:
                logger.info(
                    "That search already has %s checked listings — will continue, not restart from zero",
                    in_progress,
                )
        else:
            logger.info("All searches in this window already finished. Nothing to do.")
            exporter.finalize_excel()
            return {"inspected": 0, "qualified": 0, "skipped": 0, "errors": 0}

        # Keep run order aligned with the planned job list (start/stop friendly).
        pending_keys = {
            (job.keyword, job.country, job.location, job.tier): job for job in pending
        }
        ordered_pending = [
            pending_keys[key]
            for job in jobs
            if (key := (job.keyword, job.country, job.location, job.tier)) in pending_keys
        ]

        combined = {"inspected": 0, "qualified": 0, "skipped": 0, "errors": 0}
        for country in config.countries:
            order = config.location_tier_orders.get(country) or LOCATION_TIERS
            for tier in order:
                tier_jobs = [
                    job
                    for job in ordered_pending
                    if job.country == country and job.tier == tier
                ]
                if not tier_jobs:
                    continue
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
                        len(config.keywords_for(country)),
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
    finally:
        progress.flush()
