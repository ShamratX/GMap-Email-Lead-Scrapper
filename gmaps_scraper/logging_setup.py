"""Process-wide logging setup."""

from __future__ import annotations

import logging
from pathlib import Path


def setup_logging(verbose: bool = False) -> None:
    logs_dir = Path("logs")
    logs_dir.mkdir(exist_ok=True)
    level = logging.DEBUG if verbose else logging.INFO

    formatter = logging.Formatter(
        "%(asctime)s | %(levelname)-8s | %(threadName)s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    root = logging.getLogger("gmaps_scraper")
    root.setLevel(level)
    root.handlers.clear()

    file_handler = logging.FileHandler(logs_dir / "scraper.log", encoding="utf-8")
    file_handler.setFormatter(formatter)
    file_handler.setLevel(level)

    console = logging.StreamHandler()
    console.setFormatter(formatter)
    console.setLevel(level)

    root.addHandler(file_handler)
    root.addHandler(console)
    root.propagate = False
