"""Track qualified-lead yield per city so we do not rescan empty locations."""

from __future__ import annotations

import json
import logging
import threading
from pathlib import Path

logger = logging.getLogger("gmaps_scraper")

STATS_PATH = Path("logs") / "location_stats.json"


class LocationYieldTracker:
    def __init__(self, path: str | Path = STATS_PATH) -> None:
        self.path = Path(path)
        self._lock = threading.Lock()
        self._rows: dict[str, dict[str, object]] = {}
        self._load()

    @staticmethod
    def _key(country: str, location: str) -> str:
        return f"{country}||{location}"

    def _load(self) -> None:
        if not self.path.exists():
            return
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            return
        if isinstance(raw, dict):
            self._rows = raw

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(self._rows, ensure_ascii=False, indent=2), encoding="utf-8")

    def record(self, country: str, location: str, tier: str, keyword: str, qualified: int) -> int:
        key = self._key(country, location)
        with self._lock:
            row = self._rows.setdefault(
                key,
                {
                    "country": country,
                    "location": location,
                    "tier": tier,
                    "qualified_leads": 0,
                    "keywords_done": [],
                },
            )
            row["qualified_leads"] = int(row.get("qualified_leads") or 0) + qualified
            done = list(row.get("keywords_done") or [])
            if keyword not in done:
                done.append(keyword)
            row["keywords_done"] = done
            total = int(row["qualified_leads"])
            self._save()
        return total

    def qualified_count(self, country: str, location: str) -> int:
        row = self._rows.get(self._key(country, location)) or {}
        return int(row.get("qualified_leads") or 0)

    def log_location_complete(self, country: str, location: str, tier: str, keywords_total: int) -> None:
        total = self.qualified_count(country, location)
        if total <= 0:
            logger.info(
                "Location done: %s | %s (%s) — 0 qualified leads. Not rescanning. Next location.",
                country,
                location,
                tier,
            )
            return
        logger.info(
            "Location done: %s | %s (%s) — %s qualified leads from %s keywords.",
            country,
            location,
            tier,
            total,
            keywords_total,
        )

    def ranked_summary(self) -> list[dict[str, object]]:
        rows = list(self._rows.values())
        rows.sort(key=lambda row: int(row.get("qualified_leads") or 0), reverse=True)
        return rows
