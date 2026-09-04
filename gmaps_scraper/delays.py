"""Randomized delay rotation between browser actions."""

from __future__ import annotations

import logging
import random
import time

logger = logging.getLogger("gmaps_scraper")

ACTION_MARKERS = (
    "search_submit",
    "feed_scroll",
    "open_listing",
    "extract_fields",
    "next_result",
    "retry_backoff",
    "consent_pause",
)


class DelayRotator:
    """Sleeps a random 3-8s (configurable) delay tagged with a rotating action marker."""

    def __init__(self, min_seconds: float, max_seconds: float) -> None:
        self.min_seconds = min_seconds
        self.max_seconds = max_seconds
        self._index = 0

    def next_marker(self, override: str | None = None) -> str:
        if override:
            return override
        marker = ACTION_MARKERS[self._index % len(ACTION_MARKERS)]
        self._index += 1
        return marker

    def sleep(self, marker: str | None = None, extra: float = 0.0) -> float:
        marker_name = self.next_marker(marker)
        duration = random.uniform(self.min_seconds, self.max_seconds) + extra
        logger.debug("[DELAY:%s] sleeping %.2fs", marker_name, duration)
        time.sleep(duration)
        return duration

    def retry_backoff(self, attempt: int) -> float:
        extra = min(12.0, 2.0 * attempt)
        return self.sleep(marker="retry_backoff", extra=extra)
