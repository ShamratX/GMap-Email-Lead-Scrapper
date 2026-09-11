"""Rebuild Australia location CSV from GeoNames (same rules as US/CA/UK)."""

from __future__ import annotations

import csv
import io
import re
import zipfile
from pathlib import Path
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data"
SOURCE = "https://download.geonames.org/export/dump/cities1000.zip"

# Empirically mapped from GeoNames cities1000 AU admin1 codes
# (does not match older admin1CodesASCII numbering).
AU_ADMIN_TO_STATE = {
    "01": "ACT",  # Canberra
    "02": "NSW",  # Sydney
    "03": "NT",  # Darwin
    "04": "QLD",  # Brisbane
    "05": "SA",  # Adelaide
    "06": "TAS",  # Hobart
    "07": "VIC",  # Melbourne
    "08": "WA",  # Perth
}

MIN_POPULATION = 5000


def tier_for(population: int) -> str:
    if population >= 250_000:
        return "large"
    if population >= 50_000:
        return "medium"
    return "small"


def _clean_city(name: str) -> str:
    return re.sub(r"^[\u02BB\u02BC\u2018\u2019\u2032\u0060'ʻʼ`]+", "", (name or "").strip())


def main() -> None:
    print(f"Downloading {SOURCE}")
    request = Request(SOURCE, headers={"User-Agent": "Mozilla/5.0"})
    raw = urlopen(request, timeout=180).read()
    archive = zipfile.ZipFile(io.BytesIO(raw))
    member = archive.namelist()[0]

    best: dict[tuple[str, str], tuple[str, str, int]] = {}
    with archive.open(member) as handle:
        for line in handle:
            parts = line.decode("utf-8", "replace").split("\t")
            if parts[8] != "AU":
                continue
            if not parts[7].startswith("PPL"):
                continue
            city = _clean_city(parts[2] or parts[1])
            admin = parts[10].strip().upper()
            state = AU_ADMIN_TO_STATE.get(admin, "")
            try:
                population = int(parts[14] or 0)
            except ValueError:
                population = 0
            if not city or not state or population < MIN_POPULATION:
                continue
            key = (city.casefold(), state)
            previous = best.get(key)
            if previous is None or population > previous[2]:
                best[key] = (city, state, population)

    rows = [
        {
            "location": f"{city}, {state}",
            "city": city,
            "state": state,
            "population": population,
            "tier": tier_for(population),
        }
        for city, state, population in best.values()
    ]
    order = {"large": 0, "medium": 1, "small": 2}
    rows.sort(
        key=lambda row: (
            order[str(row["tier"])],
            -int(row["population"]),
            str(row["city"]),
            str(row["state"]),
        )
    )
    out = DATA / "au_locations.csv"
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(
            handle, fieldnames=["location", "city", "state", "population", "tier"]
        )
        writer.writeheader()
        writer.writerows(rows)
    counts = {tier: sum(1 for row in rows if row["tier"] == tier) for tier in order}
    print(f"Wrote {out} ({len(rows)} places) -> {counts}")
    print(f"Source: GeoNames cities1000 (CC-BY), AU population >= {MIN_POPULATION}.")


if __name__ == "__main__":
    main()
