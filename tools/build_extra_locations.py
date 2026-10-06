"""Build location CSVs for IE, NL, DK, SE, BE, FI, SG from GeoNames (same rules as US/CA/UK/AU)."""

from __future__ import annotations

import csv
import io
import re
import zipfile
from pathlib import Path
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data"
CITIES = "https://download.geonames.org/export/dump/cities1000.zip"
ADMIN1 = "https://download.geonames.org/export/dump/admin1CodesASCII.txt"

COUNTRIES = ("IE", "NL", "DK", "SE", "BE", "FI", "SG")
MIN_POPULATION = 5000


def tier_for(population: int) -> str:
    if population >= 75_000:
        return "large"
    if population >= 20_000:
        return "medium"
    return "small"


def _clean_city(name: str) -> str:
    return re.sub(r"^[\u02BB\u02BC\u2018\u2019\u2032\u0060'ʻʼ`]+", "", (name or "").strip())


def _fetch(url: str) -> bytes:
    request = Request(url, headers={"User-Agent": "Mozilla/5.0"})
    return urlopen(request, timeout=180).read()


def _admin_names() -> dict[str, str]:
    names: dict[str, str] = {}
    for line in _fetch(ADMIN1).decode("utf-8", "replace").splitlines():
        parts = line.split("\t")
        if len(parts) >= 2 and parts[0].split(".")[0] in COUNTRIES:
            names[parts[0]] = parts[2] if len(parts) > 2 and parts[2] else parts[1]
    return names


def main() -> None:
    print(f"Downloading {CITIES}")
    archive = zipfile.ZipFile(io.BytesIO(_fetch(CITIES)))
    admin_names = _admin_names()

    best: dict[str, dict[tuple[str, str], tuple[str, str, int]]] = {c: {} for c in COUNTRIES}
    with archive.open(archive.namelist()[0]) as handle:
        for line in handle:
            parts = line.decode("utf-8", "replace").split("\t")
            country = parts[8]
            if country not in COUNTRIES or not parts[7].startswith("PPL"):
                continue
            city = _clean_city(parts[2] or parts[1])
            # Singapore is a city-state: no regions worth adding to the search text.
            state = "Singapore" if country == "SG" else admin_names.get(
                f"{country}.{parts[10].strip()}", ""
            )
            try:
                population = int(parts[14] or 0)
            except ValueError:
                population = 0
            if not city or not state or population < MIN_POPULATION:
                continue
            key = (city.casefold(), state)
            previous = best[country].get(key)
            if previous is None or population > previous[2]:
                best[country][key] = (city, state, population)

    order = {"large": 0, "medium": 1, "small": 2}
    DATA.mkdir(parents=True, exist_ok=True)
    for country in COUNTRIES:
        rows = [
            {
                "location": city if country == "SG" else f"{city}, {state}",
                "city": city,
                "state": state,
                "population": population,
                "tier": tier_for(population),
            }
            for city, state, population in best[country].values()
        ]
        rows.sort(
            key=lambda row: (
                order[str(row["tier"])],
                -int(row["population"]),
                str(row["city"]),
                str(row["state"]),
            )
        )
        out = DATA / f"{country.lower()}_locations.csv"
        with out.open("w", newline="", encoding="utf-8") as handle:
            writer = csv.DictWriter(
                handle, fieldnames=["location", "city", "state", "population", "tier"]
            )
            writer.writeheader()
            writer.writerows(rows)
        counts = {tier: sum(1 for row in rows if row["tier"] == tier) for tier in order}
        print(f"Wrote {out.name} ({len(rows)} places) -> {counts}")
    print(f"Source: GeoNames cities1000 (CC-BY), population >= {MIN_POPULATION}.")


if __name__ == "__main__":
    main()
