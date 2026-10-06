"""CLI entry point for the Google Maps B2B lead scraper."""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import replace
from pathlib import Path

from gmaps_scraper.config import AppConfig, ConfigError, SUPPORTED_COUNTRIES, load_config
from gmaps_scraper.exporter import (
    LeadExporter,
    country_output_paths,
    iter_country_output_paths,
    request_empty_leads,
)
from gmaps_scraper.logging_setup import setup_logging
from gmaps_scraper.progress import ProgressTracker
from gmaps_scraper.scraper import (
    JobWindow,
    apply_job_window,
    build_jobs,
    format_job,
    run_scraper,
)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Google Maps B2B lead scraper "
            "(website+email required, filters from config.json)."
        ),
    )
    parser.add_argument(
        "--config",
        default="config.json",
        help="Path to config.json (default: ./config.json)",
    )
    parser.add_argument(
        "--country",
        action="append",
        dest="countries",
        metavar="CODE",
        help=(
            "Run only this country without editing config.json "
            "(US, CA, UK, AU, IE, NL, DK, SE, BE, FI, SG). Repeatable or comma-separated: "
            "--country US  or  --country US,CA"
        ),
    )
    parser.add_argument(
        "--start-from",
        default="",
        metavar="ANCHOR",
        help=(
            "Start at this keyword and/or city (inclusive). "
            'Examples: --start-from "Cairns, QLD"  or  '
            '--start-from "Pressure washing"  or  '
            '--start-from "Pressure washing @ Cairns, QLD"'
        ),
    )
    parser.add_argument(
        "--stop-at",
        default="",
        metavar="ANCHOR",
        help=(
            "Stop after this keyword and/or city (inclusive). "
            'Examples: --stop-at "Townsville, QLD"  or  '
            '--stop-at "Car detailing"  or  '
            '--stop-at "Car detailing @ Melbourne, VIC"'
        ),
    )
    parser.add_argument(
        "--headless",
        action="store_true",
        help="Override config and run Chromium headless.",
    )
    parser.add_argument(
        "--workers",
        type=int,
        default=None,
        help="Override scraper.max_workers.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print the generated search jobs and exit.",
    )
    parser.add_argument(
        "--reset-progress",
        action="store_true",
        help="Forget resume checkpoints and start all searches from the beginning.",
    )
    parser.add_argument(
        "--clean-start",
        action="store_true",
        help=(
            "Full fresh start: clear progress, location stats, and lead sheets "
            "(CSV/XLSX), then begin from the first keyword/city. "
            "With --country, only that country's leads/progress are cleared."
        ),
    )
    parser.add_argument(
        "-v",
        "--verbose",
        action="store_true",
        help="Enable debug logging, including delay markers.",
    )
    return parser.parse_args()


def _parse_country_args(raw_values: list[str] | None) -> list[str] | None:
    if not raw_values:
        return None
    selected: list[str] = []
    seen: set[str] = set()
    for raw in raw_values:
        for part in str(raw).replace(";", ",").split(","):
            code = part.strip().upper()
            if not code or code in seen:
                continue
            seen.add(code)
            selected.append(code)
    return selected


def _apply_country_filter(config: AppConfig, selected: list[str] | None) -> AppConfig:
    """Narrow active countries for this run only (config file unchanged)."""
    if not selected:
        return config
    unknown = [c for c in selected if c not in SUPPORTED_COUNTRIES]
    if unknown:
        raise ConfigError(
            f"Unsupported --country {unknown}. Allowed: {', '.join(SUPPORTED_COUNTRIES)}"
        )
    missing = [c for c in selected if c not in config.countries]
    if missing:
        configured = ", ".join(config.countries) or "(none)"
        raise ConfigError(
            f"--country {missing} not in config countries [{configured}]. "
            "Add them under config.json 'countries' first (settings can stay)."
        )
    # Preserve the order from --country when provided.
    return replace(config, countries=selected)


def _try_unlink(path: Path) -> str:
    if not path.exists():
        return f"  skip (missing): {path}"
    try:
        path.unlink()
        return f"  deleted: {path}"
    except PermissionError:
        return f"  locked (will ignore old data): {path}"
    except OSError as exc:
        return f"  failed ({exc}): {path}"


def clean_start(config: AppConfig) -> list[str]:
    """Wipe resume state and lead outputs so the next run is fully fresh."""
    messages: list[str] = ["Clean start:"]
    # Always force exporter to ignore old sheet rows, even if Excel locks the file.
    request_empty_leads()
    messages.append("  marked: lead sheets will start empty")

    messages.append(_clear_progress_for_countries(config.countries))
    messages.append(_clear_location_stats_for_countries(config.countries))

    csv_path = Path(config.output.csv_path)
    xlsx_path = Path(config.output.xlsx_path)

    for country, country_csv, country_xlsx in iter_country_output_paths(
        csv_path, xlsx_path, config.countries
    ):
        messages.append(_try_unlink(country_csv))
        messages.append(_try_unlink(country_xlsx))

    # Only remove legacy combined files when wiping every configured market.
    # (Avoid deleting shared legacy files during a single-country clean-start.)
    return messages


def _job_country(key: str) -> str:
    parts = str(key).split("||")
    return parts[1].upper() if len(parts) >= 2 else ""


def _clear_progress_for_countries(countries: list[str]) -> str:
    progress_file = Path("logs") / "progress.json"
    if not progress_file.exists():
        return "  skip (missing): logs/progress.json"
    target = {c.upper() for c in countries}
    try:
        raw = json.loads(progress_file.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError) as exc:
        return f"  failed reading progress ({exc})"

    completed = [
        key for key in (raw.get("completed_jobs") or []) if _job_country(key) not in target
    ]
    visited = {
        key: values
        for key, values in (raw.get("visited") or {}).items()
        if _job_country(key) not in target
    }
    removed = len(raw.get("completed_jobs") or []) - len(completed)
    payload = {"completed_jobs": completed, "visited": visited}
    try:
        progress_file.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
    except OSError as exc:
        return f"  failed writing progress ({exc})"
    return f"  cleared progress for {', '.join(sorted(target))} ({removed} jobs)"


def _clear_location_stats_for_countries(countries: list[str]) -> str:
    stats_file = Path("logs") / "location_stats.json"
    if not stats_file.exists():
        return "  skip (missing): logs/location_stats.json"
    target = {c.upper() for c in countries}
    try:
        raw = json.loads(stats_file.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError) as exc:
        return f"  failed reading location stats ({exc})"

    if isinstance(raw, dict) and isinstance(raw.get("locations"), list):
        rows = raw["locations"]
        kept = [
            row
            for row in rows
            if str((row or {}).get("country") or "").upper() not in target
        ]
        removed = len(rows) - len(kept)
        raw["locations"] = kept
        payload = raw
    elif isinstance(raw, list):
        kept = [
            row
            for row in raw
            if str((row or {}).get("country") or "").upper() not in target
        ]
        removed = len(raw) - len(kept)
        payload = kept
    else:
        return "  skip (unknown location stats format)"

    try:
        stats_file.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
    except OSError as exc:
        return f"  failed writing location stats ({exc})"
    return f"  cleared location stats for {', '.join(sorted(target))} ({removed} rows)"


def reset_progress_only(countries: list[str] | None = None) -> str:
    progress_file = Path("logs") / "progress.json"
    if not progress_file.exists():
        return "No progress file found."
    if countries:
        return _clear_progress_for_countries(countries).lstrip("  ")
    empty = '{"completed_jobs": [], "visited": {}}'
    try:
        progress_file.unlink()
        return "Progress reset. Next run starts from the first search."
    except PermissionError:
        try:
            progress_file.parent.mkdir(parents=True, exist_ok=True)
            progress_file.write_text(empty, encoding="utf-8")
            return "Progress reset (file was locked; cleared contents)."
        except OSError as exc:
            return f"Could not reset progress: {exc}"


def _print_resume_status(jobs: list, countries: list[str]) -> None:
    progress = ProgressTracker()
    pending = [
        job
        for job in jobs
        if not progress.is_job_done(job.keyword, job.country, job.location)
    ]
    done = len(jobs) - len(pending)
    print(f"Progress in this run list: {done} finished, {len(pending)} remaining")
    if not jobs:
        return
    print(f"Window first : {format_job(jobs[0])}")
    print(f"Window last  : {format_job(jobs[-1])}")
    if pending:
        print(f"Next start   : {format_job(pending[0])}")
    else:
        print("Next start   : (all searches in this window already done)")

    # Show last finished job for these countries from the global progress file.
    country_set = {c.upper() for c in countries}
    last_finished = ""
    for key in progress.completed:
        parts = str(key).split("||")
        if len(parts) >= 3 and parts[1].upper() in country_set:
            last_finished = f"{parts[0]} | {parts[1]} | {parts[2]}"
    if last_finished:
        print(f"Last saved   : {last_finished}")


def main() -> int:
    args = parse_args()
    setup_logging(verbose=args.verbose)

    try:
        config = load_config(args.config)
        config = _apply_country_filter(config, _parse_country_args(args.countries))
    except ConfigError as exc:
        print(f"Config error: {exc}", file=sys.stderr)
        return 2

    runtime = config.scraper
    if args.headless:
        runtime = replace(runtime, headless=True)
    if args.workers:
        runtime = replace(runtime, max_workers=max(1, args.workers))
    if runtime is not config.scraper:
        config = replace(config, scraper=runtime)

    if args.clean_start:
        for line in clean_start(config):
            print(line)
        print(
            "Fresh run for "
            f"{', '.join(config.countries)}: first keyword + first city, empty lead sheets."
        )
    elif args.reset_progress:
        print(reset_progress_only(config.countries if args.countries else None))

    window = JobWindow(
        start_from=(args.start_from or "").strip(),
        stop_at=(args.stop_at or "").strip(),
    )
    try:
        jobs = build_jobs(config)
        jobs = apply_job_window(jobs, window)
    except ValueError as exc:
        print(f"Start/stop error: {exc}", file=sys.stderr)
        return 2

    print(f"Running countries: {', '.join(config.countries)}")
    print(f"Generated {len(jobs)} search jobs. Workers: {config.scraper.max_workers}")
    if window.start_from or window.stop_at:
        print(
            "Window: "
            f"start-from={window.start_from or '(beginning)'} | "
            f"stop-at={window.stop_at or '(end)'}"
        )
    for country in config.countries:
        filters = config.filters_for(country)
        keywords = config.keywords_for(country)
        print(
            f"Filters [{country}]: require website={filters.require_website}, reviews "
            f"{filters.min_reviews}-{filters.max_reviews}, rating "
            f"{filters.min_rating}-{filters.max_rating}, keywords={len(keywords)}"
        )
    _print_resume_status(jobs, config.countries)

    if args.dry_run:
        for job in jobs:
            print(f"  - {format_job(job)}")
        return 0

    exporter = LeadExporter(
        csv_path=config.output.csv_path,
        xlsx_path=config.output.xlsx_path,
        write_excel=config.output.write_excel,
        countries=config.countries,
    )

    try:
        stats = run_scraper(config, exporter, jobs=jobs, window=None)
    except KeyboardInterrupt:
        print("\nStopped. Progress saved.")
        print("Run the same command again to continue from the next unfinished search.")
        exporter.finalize_excel()
        return 130
    except Exception as exc:
        print(f"Scraper failed: {exc}", file=sys.stderr)
        exporter.finalize_excel()
        return 1

    print("-" * 56)
    print(f"Inspected listings : {stats['inspected']}")
    print(f"Qualified leads    : {stats['qualified']}")
    print(f"Skipped            : {stats['skipped']}")
    print(f"Errors             : {stats['errors']}")
    for country in config.countries:
        csv_path, xlsx_path = country_output_paths(
            config.output.csv_path, config.output.xlsx_path, country
        )
        print(f"CSV [{country}]         : {csv_path.resolve()}")
        if config.output.write_excel:
            print(f"Excel [{country}]       : {xlsx_path.resolve()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
