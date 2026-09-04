"""CSV / Excel export with incremental, thread-safe writes.

Always uses only the two configured output files (csv + xlsx).
If a file is locked (Excel open), rows stay in memory and writes retry —
never creates extra timestamped lead files.
"""

from __future__ import annotations

import csv
import logging
import re
import threading
import time
from pathlib import Path

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from gmaps_scraper.extractor import extract_place_id, listing_dedupe_key

logger = logging.getLogger("gmaps_scraper")

FIELDNAMES = [
    "business_name",
    "phone",
    "whatsapp",
    "address",
    "star_rating",
    "review_count",
    "keyword",
    "country",
    "search_location",
    "maps_url",
    "lead_score",
    "priority",
    "business_status",
    "email_template",
]


def email_greeting(name: str) -> str:
    cleaned = (name or "").strip()
    if not cleaned:
        return ""
    return f'Hi "{cleaned}"'


def _phone_for_csv(phone: str) -> str:
    """Keep leading + when Excel opens the CSV (otherwise + is stripped)."""
    value = (phone or "").strip()
    if value.startswith("+"):
        return f'="{value}"'
    return value


def _phone_from_csv(phone: str) -> str:
    value = (phone or "").strip()
    match = re.match(r'^="(\+[^"]+)"$', value)
    if match:
        return match.group(1)
    if value.startswith("=") and value[1:].startswith("+"):
        return value[1:].strip('"')
    return value


class LeadExporter:
    def __init__(self, csv_path: str | Path, xlsx_path: str | Path, write_excel: bool) -> None:
        self.csv_path = Path(csv_path)
        self.xlsx_path = Path(xlsx_path)
        self.write_excel = write_excel
        self._lock = threading.Lock()
        self._rows: list[dict[str, str]] = []
        self._seen: set[str] = set()
        self._seen_urls: set[str] = set()
        self._seen_places: set[str] = set()
        self._csv_dirty = False
        self._init_csv()

    def _row_for_csv(self, row: dict[str, str]) -> dict[str, str]:
        out = {field: row.get(field, "") for field in FIELDNAMES}
        out["phone"] = _phone_for_csv(out.get("phone") or "")
        return out

    def _write_csv_snapshot(self, rows: list[dict[str, str]]) -> bool:
        """Write full CSV to the configured path only. Returns False if locked."""
        self.csv_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            with self.csv_path.open("w", newline="", encoding="utf-8-sig") as handle:
                writer = csv.DictWriter(handle, fieldnames=FIELDNAMES, extrasaction="ignore")
                writer.writeheader()
                for row in rows:
                    writer.writerow(self._row_for_csv(row))
            self._csv_dirty = False
            return True
        except PermissionError:
            self._csv_dirty = True
            logger.warning(
                "%s is locked (close Excel). Leads kept in memory; will retry.",
                self.csv_path.name,
            )
            return False

    def _append_csv_row(self, row: dict[str, str]) -> bool:
        try:
            with self.csv_path.open("a", newline="", encoding="utf-8-sig") as handle:
                writer = csv.DictWriter(handle, fieldnames=FIELDNAMES, extrasaction="ignore")
                writer.writerow(self._row_for_csv(row))
            return True
        except PermissionError:
            self._csv_dirty = True
            logger.warning(
                "%s is locked (close Excel). Lead saved in memory; will retry.",
                self.csv_path.name,
            )
            return False

    def _init_csv(self) -> None:
        preferred = self.csv_path
        preferred.parent.mkdir(parents=True, exist_ok=True)

        loaded: list[dict[str, str]] = []
        existing_fields: list[str] = []
        if preferred.exists():
            try:
                with preferred.open("r", newline="", encoding="utf-8-sig") as handle:
                    reader = csv.DictReader(handle)
                    existing_fields = list(reader.fieldnames or [])
                    for row in reader:
                        normalized = {field: (row.get(field) or "") for field in FIELDNAMES}
                        normalized["phone"] = _phone_from_csv(normalized.get("phone") or "")
                        # Legacy CSV may still contain phone without mapping above.
                        if not normalized["phone"] and row.get("phone"):
                            normalized["phone"] = _phone_from_csv(row.get("phone") or "")
                        loaded.append(normalized)
                        self._remember_row(normalized)
            except PermissionError:
                logger.warning(
                    "Could not read %s (locked). Continuing with in-memory leads only.",
                    preferred.name,
                )
                loaded = []
                existing_fields = []

        self._rows = loaded
        for row in self._rows:
            if not (row.get("email_template") or "").strip():
                row["email_template"] = email_greeting(row.get("business_name") or "")

        if not preferred.exists() or existing_fields != FIELDNAMES:
            if not self._write_csv_snapshot(self._rows):
                logger.warning("Will keep writing when %s becomes free.", preferred.name)
            return

        try:
            with preferred.open("a", encoding="utf-8-sig"):
                pass
        except PermissionError:
            self._csv_dirty = True
            logger.warning(
                "%s is locked (close Excel). Using in-memory buffer until it unlocks.",
                preferred.name,
            )

    @staticmethod
    def _norm_name(value: str) -> str:
        cleaned = re.sub(r"[^a-z0-9\s]", " ", (value or "").casefold())
        return re.sub(r"\s+", " ", cleaned).strip()

    @staticmethod
    def _norm_phone(value: str) -> str:
        digits = re.sub(r"\D", "", value or "")
        if digits.startswith("00"):
            digits = digits[2:]
        if len(digits) == 11 and digits.startswith("1"):
            return digits[1:]
        if digits.startswith("44") and len(digits) >= 11:
            return digits[2:]
        if digits.startswith("0") and len(digits) >= 10:
            return digits[1:]
        return digits

    def _all_keys(self, row: dict[str, str]) -> list[str]:
        keys: list[str] = []
        place_id = extract_place_id(row.get("maps_url") or "")
        if place_id:
            keys.append(f"id:{place_id}")
        name = self._norm_name(row.get("business_name") or "")
        phone = self._norm_phone(row.get("phone") or "")
        address = self._norm_name(row.get("address") or "")
        if name and phone:
            keys.append(f"np:{name}|{phone}")
        if name and address:
            keys.append(f"na:{name}|{address}")
        return keys

    def _remember_row(self, row: dict[str, str]) -> None:
        for key in self._all_keys(row):
            self._seen.add(key)
        url = row.get("maps_url") or ""
        if url:
            self._seen_urls.add(listing_dedupe_key(url))
        place_id = extract_place_id(url)
        if place_id:
            self._seen_places.add(place_id)

    def claim_listing(self, url: str) -> bool:
        """Return False if this Maps listing is already queued, visited, or exported."""
        url_key = listing_dedupe_key(url)
        place_id = extract_place_id(url)
        with self._lock:
            if url_key and url_key in self._seen_urls:
                return False
            if place_id and (place_id in self._seen_places or f"id:{place_id}" in self._seen):
                return False
            if url_key:
                self._seen_urls.add(url_key)
            if place_id:
                self._seen_places.add(place_id)
            return True

    def append(self, lead: dict[str, str]) -> bool:
        """Write one qualified lead. Returns False if duplicate."""
        keys = self._all_keys(lead)
        with self._lock:
            if any(key in self._seen for key in keys):
                return False
            for key in keys:
                self._seen.add(key)
            self._remember_row(lead)
            self._rows.append(lead)
            if self._csv_dirty:
                self._write_csv_snapshot(self._rows)
            else:
                if not self._append_csv_row(lead):
                    # Locked mid-append: flush full snapshot when possible later.
                    pass
        return True

    def _save_xlsx(self, rows: list[dict[str, str]]) -> bool:
        workbook = Workbook()
        sheet = workbook.active
        sheet.title = "Leads"
        header_font = Font(bold=True, color="FFFFFF")
        header_fill = PatternFill("solid", fgColor="1F4E79")
        for col, name in enumerate(FIELDNAMES, start=1):
            cell = sheet.cell(row=1, column=col, value=name.replace("_", " ").title())
            cell.font = header_font
            cell.fill = header_fill
            cell.alignment = Alignment(horizontal="center")

        for row_index, row in enumerate(rows, start=2):
            for col, name in enumerate(FIELDNAMES, start=1):
                value = row.get(name, "")
                cell = sheet.cell(row=row_index, column=col, value=value)
                if name == "phone":
                    cell.number_format = "@"
                    cell.value = str(value or "")
                if name == "star_rating" and value != "":
                    try:
                        cell.value = float(value)
                    except (TypeError, ValueError):
                        cell.value = str(value)
                if name == "whatsapp":
                    status = (row.get("whatsapp") or "").strip()
                    if status.startswith("✅"):
                        cell.font = Font(color="198754", bold=True)
                    elif status == "No":
                        cell.font = Font(color="6C757D")
                    elif status == "Unknown":
                        cell.font = Font(color="FD7E14")

        sheet.auto_filter.ref = f"A1:{get_column_letter(len(FIELDNAMES))}{max(1, len(rows) + 1)}"
        sheet.freeze_panes = "A2"
        for col, name in enumerate(FIELDNAMES, start=1):
            width = max(len(name) + 4, 14)
            for row in rows:
                width = max(width, min(len(str(row.get(name, ""))), 48))
            sheet.column_dimensions[get_column_letter(col)].width = width

        self.xlsx_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            workbook.save(self.xlsx_path)
            return True
        except PermissionError:
            logger.warning(
                "%s is locked (close Excel). Will keep CSV; reopen Excel later to refresh xlsx.",
                self.xlsx_path.name,
            )
            return False

    def finalize_excel(self) -> None:
        with self._lock:
            self._rows.sort(
                key=lambda row: int(float(row.get("lead_score") or 0)),
                reverse=True,
            )
            rows = list(self._rows)

        # Retry a few times so a briefly locked file still lands on the only 2 outputs.
        for attempt in range(6):
            csv_ok = self._write_csv_snapshot(rows)
            xlsx_ok = True
            if self.write_excel:
                xlsx_ok = self._save_xlsx(rows)
            if csv_ok and xlsx_ok:
                if self.write_excel:
                    logger.info("Excel workbook saved to %s (%s leads)", self.xlsx_path, len(rows))
                return
            time.sleep(0.5 * (attempt + 1))

        logger.warning(
            "Could not fully flush outputs (file locked). In-memory leads: %s. "
            "Close Excel and run finalize again, or restart after closing the sheet.",
            len(rows),
        )

    def count(self) -> int:
        with self._lock:
            return len(self._rows)
