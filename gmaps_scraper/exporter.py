"""CSV / Excel export with incremental, thread-safe writes.

One CSV + one XLSX per country, derived from output.csv_path / output.xlsx_path:
  google_maps_leads.csv  -> google_maps_leads_US.csv, google_maps_leads_CA.csv, ...
  google_maps_leads.xlsx -> google_maps_leads_US.xlsx, ...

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

from gmaps_scraper.extractor import (
    _normalize_phone,
    extract_place_id,
    listing_dedupe_key,
)
from gmaps_scraper.config import OutputConfig

logger = logging.getLogger("gmaps_scraper")

FIELDNAMES = [
    "business_name",
    "phone",
    "whatsapp",
    "website",
    "email",
    "address",
    "star_rating",
    "review_count",
    "keyword",
    "country",
    "search_location",
    "maps_url",
    "business_status",
    "email_template",
    "email_template_2",
]


def email_greeting(name: str) -> str:
    cleaned = (name or "").strip()
    if not cleaned:
        return ""
    return f"Hi {cleaned},"


def clean_place_label(value: str) -> str:
    """Remove leading glottal/quote marks from place names (e.g. 'Ahuimanu → Ahuimanu)."""
    text = (value or "").strip().strip('"')
    text = re.sub(r"^[\u02BB\u02BC\u2018\u2019\u2032\u0060'ʻʼ`]+", "", text).strip()
    return text


def sheet_safe_email_text(value: str) -> str:
    """Clean email text; keep blank-line section spacing for Sheets/Excel."""
    text = (value or "").strip().strip('"').strip("'")
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    # Fix already-filled messages that still contain a leading city okina/quote.
    text = re.sub(r"\bin [\u02BB\u02BC\u2018\u2019\u2032\u0060'ʻʼ`]+\s*", "in ", text)
    lines = [re.sub(r" {2,}", " ", line).strip() for line in text.split("\n")]
    parts: list[str] = []
    blank_pending = False
    for line in lines:
        if not line:
            blank_pending = True
            continue
        if parts and blank_pending:
            parts.append("")
        parts.append(line)
        blank_pending = False
    return "\n".join(parts).strip().strip('"')


def sanitize_export_row(row: dict[str, str]) -> dict[str, str]:
    """Normalize sheet fields that commonly look messy in Excel/Google Sheets."""
    out = {field: (row.get(field) or "") for field in FIELDNAMES}
    out["search_location"] = clean_place_label(out.get("search_location") or "")
    out["email_template"] = sheet_safe_email_text(out.get("email_template") or "")
    out["email_template_2"] = sheet_safe_email_text(out.get("email_template_2") or "")
    out["country"] = (out.get("country") or "").strip().upper()
    phone = _phone_from_csv(out.get("phone") or "")
    if phone:
        # Re-apply E.164 so Excel/Sheets save/reload cannot leave bare digits.
        out["phone"] = _normalize_phone(phone, out["country"])
    else:
        out["phone"] = ""
    return out


def fill_email_template(template: str, values: dict[str, str]) -> str:
    """Fill [placeholders] from lead fields. Keeps unmatched tokens as-is."""
    text = template or ""
    if not text.strip():
        return email_greeting(values.get("business_name") or "")

    company = (values.get("business_name") or "").strip().strip('"') or "there"
    business_type = (values.get("keyword") or "").strip() or "local"
    city = clean_place_label(values.get("search_location") or "") or "your area"
    reviews = (values.get("review_count") or "").strip() or "several"
    rating = (values.get("star_rating") or "").strip() or "good"

    replacements = {
        "[Company Name]": company,
        "[company name]": company,
        "[Business Name]": company,
        "[business name]": company,
        "[business type]": business_type,
        "[Business Type]": business_type,
        "[city]": city,
        "[City]": city,
        "[X]": reviews,
        "[x]": rating,
        "[business_name]": company,
        "[search_location]": city,
        "[review_count]": reviews,
        "[rating]": rating,
        "{{business_name}}": company,
        "{{keyword}}": business_type,
        "{{search_location}}": city,
        "{{star_rating}}": rating,
        "{{review_count}}": reviews,
    }
    for token, value in replacements.items():
        text = text.replace(token, value)
    return sheet_safe_email_text(text)


def _phone_for_csv(phone: str) -> str:
    """Keep leading + when Excel opens the CSV (otherwise + is stripped)."""
    value = (phone or "").strip()
    if not value:
        return ""
    if not value.startswith("+"):
        # Digits-only cells still need formula wrap after later normalize.
        value = f"+{value}" if value[:1].isdigit() else value
    if value.startswith("+"):
        return f'="{value}"'
    return value


def _phone_from_csv(phone: str) -> str:
    """Undo Excel/Sheets CSV protections and recover a dialable phone string."""
    value = (phone or "").strip()
    if not value:
        return ""
    # Common Excel text/formula forms: =" +1...", ="+1...", '+1...
    match = re.match(r'^="(\+?[^"]+)"$', value)
    if match:
        value = match.group(1).strip()
    elif value.startswith("="):
        value = value[1:].strip().strip('"').strip()
    if value.startswith("'"):
        value = value[1:].strip()
    return value


def country_output_paths(
    csv_path: str | Path,
    xlsx_path: str | Path,
    country: str,
) -> tuple[Path, Path]:
    """Build per-country paths from the configured base output names."""
    code = (country or "").strip().upper() or "XX"
    csv_base = Path(csv_path)
    xlsx_base = Path(xlsx_path)
    return (
        csv_base.with_name(f"{csv_base.stem}_{code}{csv_base.suffix}"),
        xlsx_base.with_name(f"{xlsx_base.stem}_{code}{xlsx_base.suffix}"),
    )


def iter_country_output_paths(
    csv_path: str | Path,
    xlsx_path: str | Path,
    countries: list[str],
) -> list[tuple[str, Path, Path]]:
    return [
        (code, *country_output_paths(csv_path, xlsx_path, code))
        for code in countries
    ]


FORCE_EMPTY_LEADS_FLAG = Path("logs") / "force_empty_leads"


def request_empty_leads() -> None:
    """Mark next exporter init to ignore existing sheet rows (used by --clean-start)."""
    FORCE_EMPTY_LEADS_FLAG.parent.mkdir(parents=True, exist_ok=True)
    FORCE_EMPTY_LEADS_FLAG.write_text("1", encoding="utf-8")


def _clear_empty_leads_flag() -> None:
    try:
        if FORCE_EMPTY_LEADS_FLAG.exists():
            FORCE_EMPTY_LEADS_FLAG.unlink()
    except OSError:
        pass


def empty_leads_requested() -> bool:
    return FORCE_EMPTY_LEADS_FLAG.exists()


class LeadExporter:
    def __init__(
        self,
        csv_path: str | Path,
        xlsx_path: str | Path,
        write_excel: bool,
        countries: list[str] | None = None,
    ) -> None:
        self.base_csv_path = Path(csv_path)
        self.base_xlsx_path = Path(xlsx_path)
        self.write_excel = write_excel
        self.countries = [str(c).strip().upper() for c in (countries or []) if str(c).strip()]
        self._lock = threading.Lock()
        self._rows_by_country: dict[str, list[dict[str, str]]] = {}
        self._seen: set[str] = set()
        self._seen_urls: set[str] = set()
        self._seen_places: set[str] = set()
        self._csv_dirty: dict[str, bool] = {}
        self._must_rewrite: dict[str, bool] = {}
        self._init_outputs()
        threading.Thread(target=self._retry_locked_loop, daemon=True).start()

    def _retry_locked_loop(self, interval: float = 10.0) -> None:
        """Flush leads held in memory while a CSV was locked, as soon as it unlocks."""
        while True:
            time.sleep(interval)
            with self._lock:
                for code, rows in self._rows_by_country.items():
                    if self._csv_dirty.get(code) or self._must_rewrite.get(code):
                        self._write_csv_snapshot(code, rows)

    def output_paths(self, country: str) -> tuple[Path, Path]:
        return country_output_paths(self.base_csv_path, self.base_xlsx_path, country)

    def all_output_paths(self) -> list[tuple[str, Path, Path]]:
        codes = list(self.countries) or list(self._rows_by_country.keys())
        return iter_country_output_paths(self.base_csv_path, self.base_xlsx_path, codes)

    def _row_for_csv(self, row: dict[str, str]) -> dict[str, str]:
        out = sanitize_export_row(row)
        out["phone"] = _phone_for_csv(out.get("phone") or "")
        return out

    def _ensure_country(self, country: str) -> str:
        code = (country or "").strip().upper() or "XX"
        if code not in self._rows_by_country:
            self._rows_by_country[code] = []
            self._csv_dirty.setdefault(code, False)
            self._must_rewrite.setdefault(code, False)
        return code

    def _write_csv_snapshot(self, country: str, rows: list[dict[str, str]]) -> bool:
        """Write full CSV for one country. Returns False if locked."""
        code = self._ensure_country(country)
        csv_path, _ = self.output_paths(code)
        csv_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            with csv_path.open("w", newline="", encoding="utf-8-sig") as handle:
                writer = csv.DictWriter(handle, fieldnames=FIELDNAMES, extrasaction="ignore")
                writer.writeheader()
                for row in rows:
                    writer.writerow(self._row_for_csv(row))
            self._csv_dirty[code] = False
            self._must_rewrite[code] = False
            _clear_empty_leads_flag()
            return True
        except PermissionError:
            self._csv_dirty[code] = True
            logger.warning(
                "%s is locked (close Excel). Leads kept in memory; will retry.",
                csv_path.name,
            )
            return False

    def _append_csv_row(self, country: str, row: dict[str, str]) -> bool:
        code = self._ensure_country(country)
        if self._must_rewrite.get(code) or self._csv_dirty.get(code):
            return self._write_csv_snapshot(code, self._rows_by_country[code])
        csv_path, _ = self.output_paths(code)
        try:
            with csv_path.open("a", newline="", encoding="utf-8-sig") as handle:
                writer = csv.DictWriter(handle, fieldnames=FIELDNAMES, extrasaction="ignore")
                writer.writerow(self._row_for_csv(row))
            _clear_empty_leads_flag()
            return True
        except PermissionError:
            self._csv_dirty[code] = True
            self._must_rewrite[code] = True
            logger.warning(
                "%s is locked (close Excel). Lead saved in memory; will retry.",
                csv_path.name,
            )
            return False

    def _load_csv_rows(self, csv_path: Path) -> tuple[list[dict[str, str]], list[str], bool]:
        loaded: list[dict[str, str]] = []
        existing_fields: list[str] = []
        needs_rewrite = False
        if not csv_path.exists():
            return loaded, existing_fields, needs_rewrite
        try:
            with csv_path.open("r", newline="", encoding="utf-8-sig") as handle:
                reader = csv.DictReader(handle)
                existing_fields = list(reader.fieldnames or [])
                for row in reader:
                    normalized = {field: (row.get(field) or "") for field in FIELDNAMES}
                    raw_phone = row.get("phone") or ""
                    normalized["phone"] = _phone_from_csv(raw_phone)
                    normalized = sanitize_export_row(normalized)
                    if not (normalized.get("email_template") or "").strip():
                        normalized["email_template"] = fill_email_template(
                            OutputConfig.email_template, normalized
                        )
                    if not (normalized.get("email_template_2") or "").strip():
                        normalized["email_template_2"] = fill_email_template(
                            OutputConfig.email_template_2, normalized
                        )
                    # Rewrite when Excel stripped + or dropped the ="..." protect wrap.
                    expected_phone_csv = _phone_for_csv(normalized.get("phone") or "")
                    if (raw_phone or "").strip() != expected_phone_csv:
                        needs_rewrite = True
                    loaded.append(normalized)
        except PermissionError:
            logger.warning(
                "Could not read %s (locked). Continuing with in-memory leads only.",
                csv_path.name,
            )
            return [], [], False
        return loaded, existing_fields, needs_rewrite

    def _init_country(self, country: str, *, force_empty: bool) -> None:
        code = self._ensure_country(country)
        csv_path, _ = self.output_paths(code)

        if force_empty:
            self._rows_by_country[code] = []
            self._must_rewrite[code] = True
            self._write_csv_snapshot(code, [])
            return

        loaded, existing_fields, phones_need_rewrite = self._load_csv_rows(csv_path)
        for row in loaded:
            row["country"] = code
            self._remember_row(row)
        self._rows_by_country[code] = loaded

        if (
            not csv_path.exists()
            or existing_fields != FIELDNAMES
            or phones_need_rewrite
        ):
            self._must_rewrite[code] = True
            self._write_csv_snapshot(code, self._rows_by_country[code])
            return

        try:
            with csv_path.open("a", encoding="utf-8-sig"):
                pass
        except PermissionError:
            self._csv_dirty[code] = True
            self._must_rewrite[code] = True
            logger.warning(
                "%s is locked (close Excel). Using in-memory buffer until it unlocks.",
                csv_path.name,
            )

    def _maybe_import_legacy_combined(self, *, force_empty: bool) -> None:
        """Split an old single google_maps_leads.csv into per-country files once."""
        if force_empty or not self.base_csv_path.exists():
            return
        # Skip if any per-country file already exists.
        for code in self.countries or ["US", "CA", "UK", "AU"]:
            csv_path, _ = self.output_paths(code)
            if csv_path.exists():
                return

        loaded, _, _ = self._load_csv_rows(self.base_csv_path)
        if not loaded:
            return

        by_country: dict[str, list[dict[str, str]]] = {}
        for row in loaded:
            code = (row.get("country") or "").strip().upper() or "XX"
            row["country"] = code
            by_country.setdefault(code, []).append(row)

        for code, rows in by_country.items():
            self._ensure_country(code)
            existing = self._rows_by_country.get(code) or []
            if existing:
                continue
            for row in rows:
                self._remember_row(row)
            self._rows_by_country[code] = rows
            self._must_rewrite[code] = True
            self._write_csv_snapshot(code, rows)
            logger.info(
                "Migrated %s leads from %s -> %s",
                len(rows),
                self.base_csv_path.name,
                self.output_paths(code)[0].name,
            )

    def _init_outputs(self) -> None:
        force_empty = empty_leads_requested()
        if force_empty:
            self._seen.clear()
            self._seen_urls.clear()
            self._seen_places.clear()

        targets = list(self.countries)
        if not targets:
            targets = ["US"]

        for code in targets:
            self._init_country(code, force_empty=force_empty)

        if force_empty:
            if all(
                not self._csv_dirty.get(code) and not self._must_rewrite.get(code)
                for code in targets
            ):
                logger.info("Lead sheets reset to empty (per country).")
            else:
                logger.warning(
                    "Some lead sheets are locked; starting empty in memory. "
                    "Close Excel so files can be overwritten."
                )
            return

        self._maybe_import_legacy_combined(force_empty=False)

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
        country = (row.get("country") or "").strip().upper()
        if name and phone:
            keys.append(f"np:{country}|{name}|{phone}")
        if name and address:
            keys.append(f"na:{country}|{name}|{address}")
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
        """Write one qualified lead. Returns False if duplicate or incomplete."""
        lead = sanitize_export_row(lead)
        if not (lead.get("website") or "").strip() or not (lead.get("email") or "").strip():
            logger.info(
                "Export skip incomplete lead (need website+email): %s",
                lead.get("business_name") or "",
            )
            return False
        code = self._ensure_country(lead.get("country") or "")
        lead["country"] = code
        keys = self._all_keys(lead)
        with self._lock:
            if any(key in self._seen for key in keys):
                return False
            for key in keys:
                self._seen.add(key)
            self._remember_row(lead)
            self._rows_by_country[code].append(lead)
            if self._must_rewrite.get(code) or self._csv_dirty.get(code):
                self._write_csv_snapshot(code, self._rows_by_country[code])
            elif not self._append_csv_row(code, lead):
                pass
        return True

    def _save_xlsx(self, country: str, rows: list[dict[str, str]]) -> bool:
        workbook = Workbook()
        sheet = workbook.active
        sheet.title = (country or "Leads")[:31] or "Leads"
        header_font = Font(bold=True, color="FFFFFF")
        header_fill = PatternFill("solid", fgColor="1F4E79")
        for col, name in enumerate(FIELDNAMES, start=1):
            cell = sheet.cell(row=1, column=col, value=name.replace("_", " ").title())
            cell.font = header_font
            cell.fill = header_fill
            cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=False)

        col_widths = {
            "business_name": 28,
            "phone": 16,
            "whatsapp": 12,
            "website": 28,
            "email": 28,
            "address": 36,
            "star_rating": 11,
            "review_count": 12,
            "keyword": 18,
            "country": 9,
            "search_location": 18,
            "maps_url": 28,
            "business_status": 14,
            "email_template": 60,
            "email_template_2": 60,
        }

        for row_index, row in enumerate(rows, start=2):
            clean = sanitize_export_row(row)
            email_lines = max(
                (clean.get("email_template") or "").count("\n") + 1,
                (clean.get("email_template_2") or "").count("\n") + 1,
            )
            sheet.row_dimensions[row_index].height = max(18, min(120, email_lines * 15))
            for col, name in enumerate(FIELDNAMES, start=1):
                value = clean.get(name, "")
                cell = sheet.cell(row=row_index, column=col, value=value)
                if name in ("email_template", "email_template_2"):
                    cell.alignment = Alignment(vertical="top", wrap_text=True)
                else:
                    cell.alignment = Alignment(vertical="center", wrap_text=False)
                if name == "phone":
                    cell.number_format = "@"
                    cell.value = str(value or "")
                if name == "star_rating" and value != "":
                    try:
                        cell.value = float(value)
                    except (TypeError, ValueError):
                        cell.value = str(value)
                if name == "whatsapp":
                    status = (clean.get("whatsapp") or "").strip()
                    if status.startswith("✅"):
                        cell.font = Font(color="198754", bold=True)
                    elif status == "No":
                        cell.font = Font(color="6C757D")
                    elif status == "Unknown":
                        cell.font = Font(color="FD7E14")

        sheet.auto_filter.ref = f"A1:{get_column_letter(len(FIELDNAMES))}{max(1, len(rows) + 1)}"
        sheet.freeze_panes = "A2"
        for col, name in enumerate(FIELDNAMES, start=1):
            sheet.column_dimensions[get_column_letter(col)].width = col_widths.get(name, 14)

        _, xlsx_path = self.output_paths(country)
        xlsx_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            workbook.save(xlsx_path)
            return True
        except PermissionError:
            logger.warning(
                "%s is locked (close Excel). Will keep CSV; reopen Excel later to refresh xlsx.",
                xlsx_path.name,
            )
            return False

    def finalize_excel(self) -> None:
        # Keep discovery/append order so Excel row numbers stay stable.
        with self._lock:
            snapshot = {code: list(rows) for code, rows in self._rows_by_country.items()}

        for attempt in range(6):
            all_ok = True
            for code, rows in snapshot.items():
                csv_ok = self._write_csv_snapshot(code, rows)
                xlsx_ok = True
                if self.write_excel:
                    xlsx_ok = self._save_xlsx(code, rows)
                if not (csv_ok and xlsx_ok):
                    all_ok = False
            if all_ok:
                if self.write_excel:
                    for code, rows in snapshot.items():
                        _, xlsx_path = self.output_paths(code)
                        logger.info(
                            "Excel workbook saved to %s (%s leads)",
                            xlsx_path,
                            len(rows),
                        )
                return
            time.sleep(0.5 * (attempt + 1))

        total = sum(len(rows) for rows in snapshot.values())
        logger.warning(
            "Could not fully flush outputs (file locked). In-memory leads: %s. "
            "Close Excel and run finalize again, or restart after closing the sheet.",
            total,
        )

    def count(self) -> int:
        with self._lock:
            return sum(len(rows) for rows in self._rows_by_country.values())
