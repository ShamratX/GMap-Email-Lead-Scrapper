# Google Maps Lead Bot

Collects Google Maps business leads (no website, phone present) into **separate CSV/Excel files per country**.

Supported countries: **US**, **CA**, **UK**, **AU**

---

## 1) Install (new PC)

Need **Python 3.10+**.

```bash
python -m pip install -r requirements.txt
python -m playwright install chromium
```

---

## 2) Quick start



---

## 3) Stop & resume (automatic — no special command)

Maps uses a scrolling result list (not numbered pages), but resume works the same idea:

1. Press **Ctrl+C** to stop anytime. Progress is saved automatically.
2. Run the **same command** again (example: `python main.py --country AU`).
3. The bot:
   - skips searches already **fully finished**
   - for a search stopped mid-way, **skips businesses already checked**
   - continues with the **remaining** listings / next cities

You will see messages like:

- `Next search: ...`
- `That search already has 40 checked listings — will continue, not restart from zero`
- `Resume: 40 listings already checked in this search — skipping them, continuing the rest`

No `--start-from` needed for normal resume. Optional start/stop anchors are only if you want a custom city/keyword window.

---

## 4) Useful commands

| Command | What it does |
|--------|----------------|
| `python main.py` | Run all countries in config, resume progress |
| `python main.py --country AU` | Run Australia only (config untouched) |
| `python main.py --country US,UK` | Run US + UK only |
| `python main.py --country AU --start-from "Cairns, QLD"` | Start at that city |
| `python main.py --country AU --stop-at "Townsville, QLD"` | Stop after that city |
| `python main.py --country AU --start-from "Cairns, QLD" --stop-at "Darwin, NT"` | City window |
| `python main.py --reset-progress` | Clear search progress for all countries (keeps lead sheets) |
| `python main.py --country AU --reset-progress` | Clear AU progress only |
| `python main.py --clean-start` | Clear progress + stats + **all** country lead sheets, then run |
| `python main.py --country AU --clean-start` | Clear **AU only** leads/progress, then run AU |
| `python main.py --dry-run` | Print jobs only (no browser) |
| `python main.py --headless` | Run browser hidden |
| `python main.py --workers 1` | Override worker count |
| `python main.py -v` | Extra debug logs |

**Excel tip:** If Excel has a sheet open, the bot still runs. Close Excel later so the file can update.

---

## 5) Output files (per country)

Base names come from `config.json` → `output`.

| Country | CSV | Excel |
|---------|-----|-------|
| US | `google_maps_leads_US.csv` | `google_maps_leads_US.xlsx` |
| CA | `google_maps_leads_CA.csv` | `google_maps_leads_CA.xlsx` |
| UK | `google_maps_leads_UK.csv` | `google_maps_leads_UK.xlsx` |
| AU | `google_maps_leads_AU.csv` | `google_maps_leads_AU.xlsx` |

Each country file is independent. Running `--country AU` only writes AU files.

---

## 6) Config explained (`config.json`)

### Active countries

```json
"countries": ["US", "CA", "UK", "AU"]
```

These are available markets. Prefer `--country AU` for day-to-day runs so you don’t edit this list.

### Per-country settings (`country.US`, `country.CA`, …)

Each country block can have:

| Setting | Meaning |
|---------|---------|
| `location_file` | City list CSV for that country |
| `keywords` | Search niches for **that country only** |
| `location_tier_order` | City size order. Example: `["medium","large"]` = skip small towns |
| `location_tier_rules` | Population cutoffs for small / medium / large |
| `filters` | Lead rules for that country (website/phone/open + reviews/rating) |

Example:

```json
"AU": {
  "location_file": "data/au_locations.csv",
  "keywords": ["Pressure washing", "Car detailing"],
  "location_tier_order": ["medium", "large", "small"],
  "location_tier_rules": {
    "small": "5000-49999",
    "medium": "50000-249999",
    "large": "250000+"
  },
  "filters": {
    "require_no_website": true,
    "require_phone": true,
    "require_address": false,
    "require_open": true,
    "exclude_franchises": true,
    "exclude_complex_web_needs": false,
    "min_reviews": 40,
    "max_reviews": 200,
    "min_rating": 0,
    "max_rating": 5
  }
}
```

You can change any filter per country (example: allow websites only in UK by setting `"require_no_website": false` under `UK.filters`).

### Shared scraper / output

- `scraper` → workers, delays, headless, retries
- `output` → base file names + email template (`[Company Name]`, `[business type]`, `[city]`, `[X]`, `[x]`)

---

## 7) City size tiers (simple)

Three lines only — one per size:

```json
"location_tier_rules": {
  "small": "5000-49999",
  "medium": "50000-249999",
  "large": "250000+"
}
```

| Line | Meaning |
|------|---------|
| `small` | 5,000–49,999 people |
| `medium` | 50,000–249,999 people |
| `large` | 250,000 people and up (`+` means no upper limit) |

Change order or skip a tier per country with `location_tier_order`:

- `["small", "medium", "large"]` → small towns first  
- `["large", "medium"]` → big cities first, **skip small**  

---

## 8) Recommended daily use

1. Keep all countries configured in `config.json`.
2. Run one market at a time:

```bash
python main.py --country US
```

3. Stop anytime with Ctrl+C; resume with the same command.
4. Open that country’s Excel file when ready (`google_maps_leads_US.xlsx`, etc.).

---

Run all countries listed in `config.json`:

```bash
python main.py
```

Run **one country only** (does **not** edit config, does **not** delete other countries’ leads):

```bash
python main.py --country US
python main.py --country CA
python main.py --country UK
python main.py --country AU

```
at **a time run multiple country run example
```bash 
python main.py --country AU,CA
```

## 9) Fresh start options

**Only restart searches** (keep leads):

```bash
python main.py --country US --reset-progress
python main.py --country CA --reset-progress
python main.py --country UK --reset-progress
python main.py --country AU --reset-progress
```

**Wipe AU leads + AU progress, then scrape AU again:**

```bash
python main.py --country US --clean-start
python main.py --country CA --clean-start
python main.py --country UK --clean-start
python main.py --country AU --clean-start
```

**Wipe everything for all countries:**
```bash
python main.py --clean-start
```
