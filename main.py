"""CLI entry point for the Google Maps B2B lead scraper."""

from __future__ import annotations

import argparse
import sys
from dataclasses import replace
from pathlib import Path

from gmaps_scraper.config import AppConfig, ConfigError, load_config
from gmaps_scraper.exporter import LeadExporter
from gmaps_scraper.logging_setup import setup_logging
from gmaps_scraper.scraper import build_jobs, run_scraper


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Google Maps B2B lead scraper (no website, rating 4.5-4.9, reviews 50-300).",
    )
    parser.add_argument(
        "--config",
        default="config.json",
        help="Path to config.json (default: ./config.json)",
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
            "(CSV/XLSX), then begin from the first keyword/city."
        ),
    )
    parser.add_argument(
        "-v",
        "--verbose",
        action="store_true",
        help="Enable debug logging, including delay markers.",
    )
    return parser.parse_args()


def _try_unlink(path: Path) -> str:
    if not path.exists():
        return f"  skip (missing): {path}"
    try:
        path.unlink()
        return f"  deleted: {path}"
    except PermissionError:
        return f"  locked (close Excel/other app): {path}"
    except OSError as exc:
        return f"  failed ({exc}): {path}"


def clean_start(config: AppConfig) -> list[str]:
    """Wipe resume state and lead outputs so the next run is fully fresh."""
    messages: list[str] = ["Clean start:"]
    messages.append(_try_unlink(Path("logs") / "progress.json"))
    messages.append(_try_unlink(Path("logs") / "location_stats.json"))

    csv_path = Path(config.output.csv_path)
    xlsx_path = Path(config.output.xlsx_path)
    messages.append(_try_unlink(csv_path))
    messages.append(_try_unlink(xlsx_path))

    # Remove leftover timestamped CSVs from older lock-fallback runs.
    stem = csv_path.stem
    parent = csv_path.parent if str(csv_path.parent) != "." else Path(".")
    for extra in sorted(parent.glob(f"{stem}_*.csv")):
        messages.append(_try_unlink(extra))

    return messages


def reset_progress_only() -> str:
    progress_file = Path("logs") / "progress.json"
    if progress_file.exists():
        try:
            progress_file.unlink()
            return "Progress reset. Next run starts from the first search."
        except PermissionError:
            return "Could not delete logs/progress.json (file locked)."
    return "No progress file found."


def main() -> int:
    args = parse_args()
    setup_logging(verbose=args.verbose)

    try:
        config = load_config(args.config)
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
        lines = clean_start(config)
        for line in lines:
            print(line)
        if any(("locked" in line) or ("failed" in line) for line in lines):
            print(
                "Clean start incomplete. Close locked files and run "
                "python main.py --clean-start again.",
                file=sys.stderr,
            )
            return 1
        print("Fresh run: first keyword + first city, empty lead sheets.")
    elif args.reset_progress:
        print(reset_progress_only())

    jobs = build_jobs(config)
    print(f"Loaded {len(config.keywords)} keywords across {len(config.countries)} countries.")
    print(f"Generated {len(jobs)} search jobs. Workers: {config.scraper.max_workers}")
    for country in config.countries:
        filters = config.filters_for(country)
        print(
            f"Filters [{country}]: no website={filters.require_no_website}, reviews "
            f"{filters.min_reviews}-{filters.max_reviews}, rating "
            f"{filters.min_rating}-{filters.max_rating}"
        )

    if args.dry_run:
        for job in jobs:
            print(f"  - [{job.tier}] {job.keyword} | {job.country} | {job.location}")
        return 0

    exporter = LeadExporter(
        csv_path=config.output.csv_path,
        xlsx_path=config.output.xlsx_path,
        write_excel=config.output.write_excel,
    )

    try:
        stats = run_scraper(config, exporter)
    except KeyboardInterrupt:
        print("\nStopped. Progress saved. Run python main.py again to continue.")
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
    print(f"CSV                : {Path(config.output.csv_path).resolve()}")
    if config.output.write_excel:
        print(f"Excel              : {Path(config.output.xlsx_path).resolve()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
