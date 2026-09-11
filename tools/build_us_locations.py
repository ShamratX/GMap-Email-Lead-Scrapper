"""Rebuild location CSVs from GeoNames (US, CA, UK).

Does not change scraper logic — data files only.
"""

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

CA_ADMIN_TO_PROVINCE = {
    "01": "AB",
    "02": "BC",
    "03": "MB",
    "04": "NB",
    "05": "NL",
    "07": "NS",
    "08": "ON",
    "09": "PE",
    "10": "QC",
    "11": "SK",
    "12": "YT",
    "13": "NT",
    "14": "NU",
}

# GeoNames country code for United Kingdom is GB.
GB_ADMIN_TO_REGION = {
    "ENG": "ENG",
    "SCT": "SCT",
    "WLS": "WLS",
    "NIR": "NIR",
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


def _write_rows(out: Path, rows: list[dict[str, object]]) -> None:
    order = {"large": 0, "medium": 1, "small": 2}
    rows.sort(
        key=lambda row: (
            order[str(row["tier"])],
            -int(row["population"]),
            str(row["city"]),
            str(row["state"]),
        )
    )
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(
            handle, fieldnames=["location", "city", "state", "population", "tier"]
        )
        writer.writeheader()
        writer.writerows(rows)
    counts = {tier: sum(1 for row in rows if row["tier"] == tier) for tier in order}
    print(f"Wrote {out} ({len(rows)} places) -> {counts}")


def main() -> None:
    print(f"Downloading {SOURCE}")
    request = Request(SOURCE, headers={"User-Agent": "Mozilla/5.0"})
    raw = urlopen(request, timeout=180).read()
    archive = zipfile.ZipFile(io.BytesIO(raw))
    member = archive.namelist()[0]

    us_best: dict[tuple[str, str], tuple[str, str, int]] = {}
    ca_best: dict[tuple[str, str], tuple[str, str, int]] = {}
    uk_best: dict[tuple[str, str], tuple[str, str, int]] = {}

    with archive.open(member) as handle:
        for line in handle:
            parts = line.decode("utf-8", "replace").split("\t")
            country = parts[8]
            if country not in {"US", "CA", "GB"}:
                continue
            if not parts[7].startswith("PPL"):
                continue
            city = _clean_city(parts[2] or parts[1])
            admin = parts[10].strip().upper()
            try:
                population = int(parts[14] or 0)
            except ValueError:
                population = 0
            if population < MIN_POPULATION or not city:
                continue

            if country == "US":
                state = admin
                if len(state) != 2:
                    continue
                key = (city.casefold(), state)
                previous = us_best.get(key)
                if previous is None or population > previous[2]:
                    us_best[key] = (city, state, population)
            elif country == "CA":
                state = CA_ADMIN_TO_PROVINCE.get(admin, "")
                if not state:
                    continue
                key = (city.casefold(), state)
                previous = ca_best.get(key)
                if previous is None or population > previous[2]:
                    ca_best[key] = (city, state, population)
            else:
                state = GB_ADMIN_TO_REGION.get(admin, "")
                if not state:
                    continue
                key = (city.casefold(), state)
                previous = uk_best.get(key)
                if previous is None or population > previous[2]:
                    uk_best[key] = (city, state, population)

    def to_rows(best: dict[tuple[str, str], tuple[str, str, int]]) -> list[dict[str, object]]:
        return [
            {
                "location": f"{city}, {state}",
                "city": city,
                "state": state,
                "population": population,
                "tier": tier_for(population),
            }
            for city, state, population in best.values()
        ]

    # Only write UK here so existing US/CA CSVs are not overwritten unexpectedly.
    uk_rows = to_rows(uk_best)
    if not uk_rows:
        raise SystemExit("No UK places found in GeoNames dump.")
    _write_rows(DATA / "uk_locations.csv", uk_rows)
    print(
        f"Source: GeoNames cities1000 (CC-BY), UK (GB) population >= {MIN_POPULATION}. "
        f"Regions: ENG/SCT/WLS/NIR."
    )


if __name__ == "__main__":
    main()
