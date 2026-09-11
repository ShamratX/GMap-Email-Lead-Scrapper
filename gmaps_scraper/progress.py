"""Resume checkpoint: skip finished searches and already-checked listings."""

from __future__ import annotations

import json
import logging
import threading
import time
from pathlib import Path

from gmaps_scraper.extractor import listing_dedupe_key

logger = logging.getLogger("gmaps_scraper")

DEFAULT_PROGRESS_PATH = Path("logs") / "progress.json"


def job_key(keyword: str, country: str, location: str) -> str:
    return f"{keyword}||{country}||{location}"


class ProgressTracker:
    def __init__(self, path: str | Path = DEFAULT_PROGRESS_PATH) -> None:
        self.path = Path(path)
        self._lock = threading.Lock()
        self.completed: set[str] = set()
        self.visited: dict[str, set[str]] = {}
        self._unsaved = 0
        self._load()

    def _load(self) -> None:
        if not self.path.exists():
            return
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError) as exc:
            logger.warning("Could not read progress file %s: %s", self.path, exc)
            return
        self.completed = set(raw.get("completed_jobs") or [])
        visited_raw = raw.get("visited") or {}
        self.visited = {key: set(values) for key, values in visited_raw.items()}
        logger.info(
            "Resume loaded: %s searches finished, %s in-progress searches with saved listings",
            len(self.completed),
            len(self.visited),
        )

    def flush(self) -> None:
        """Force-save progress to disk (call on Ctrl+C / shutdown)."""
        with self._lock:
            self._dump(force=True)

    def visited_count(self, keyword: str, country: str, location: str) -> int:
        key = job_key(keyword, country, location)
        with self._lock:
            return len(self.visited.get(key) or ())

    def _dump(self, force: bool = False) -> None:
        if not force and self._unsaved < 2:
            return
        payload = {
            "completed_jobs": sorted(self.completed),
            "visited": {key: sorted(values) for key, values in self.visited.items()},
        }
        self.path.parent.mkdir(parents=True, exist_ok=True)
        data = json.dumps(payload, ensure_ascii=False, indent=2)
        last_error: OSError | None = None
        for attempt in range(8):
            try:
                self.path.write_text(data, encoding="utf-8")
                self._unsaved = 0
                return
            except OSError as exc:
                last_error = exc
                time.sleep(0.08 * (attempt + 1))
        logger.warning("Could not save progress file: %s", last_error)

    def is_job_done(self, keyword: str, country: str, location: str) -> bool:
        return job_key(keyword, country, location) in self.completed

    def is_listing_done(self, keyword: str, country: str, location: str, url: str) -> bool:
        key = job_key(keyword, country, location)
        listing = listing_dedupe_key(url)
        with self._lock:
            return listing in self.visited.get(key, set())

    def mark_listing_done(self, keyword: str, country: str, location: str, url: str) -> None:
        key = job_key(keyword, country, location)
        listing = listing_dedupe_key(url)
        if not listing:
            return
        with self._lock:
            self.visited.setdefault(key, set()).add(listing)
            self._unsaved += 1
            # Save often so Ctrl+C mid-search still resumes past checked listings.
            self._dump(force=self._unsaved >= 1)

    def mark_job_done(self, keyword: str, country: str, location: str) -> None:
        key = job_key(keyword, country, location)
        with self._lock:
            self.completed.add(key)
            self.visited.pop(key, None)
            self._unsaved += 1
            self._dump(force=True)
        logger.info("Checkpoint: finished %s | %s | %s", keyword, country, location)
