# Google Maps Lead Bot

Collect Google Maps business leads that have **no website + a phone number** and save them into separate CSV/Excel files for each country.

**Supported countries:** US · CA · UK · AU · IE · NL · DK · SE · BE · FI · SG

---

## 1. Installation

Requires **Python 3.10+**.

```bash
python -m pip install -r requirements.txt
python -m playwright install chromium
```

---

## 2. Quick Start

Run all countries configured in `config.json`:

```bash
python main.py
```

Run a specific country:

```bash
python main.py --country AU
```

Run multiple countries:

```bash
python main.py --country AU,CA
```

---

## 3. Stop & Resume

The bot automatically saves progress, so you can stop and continue without restarting from zero.

### How it works

1. Press **Ctrl+C** to stop anytime.
2. Progress is saved automatically.
3. Run the **same command** again.

Example:

```bash
python main.py --country AU
```

The bot will:

* Skip searches that are already fully finished.
* For a search stopped mid-way, skip businesses already checked.
* Continue with the remaining listings.
* Continue to the next cities automatically.

You may see messages such as:

```text
Next search: ...
That search already has 40 checked listings — will continue, not restart from zero
Resume: 40 listings already checked in this search — skipping them, continuing the rest
```

> No `--start-from` is required for normal resume.

`--start-from` and `--stop-at` are optional and only needed when you want a custom city/keyword window.

---

## 4. Useful Commands

| Command                                                                         | What it does                                                 |
| ------------------------------------------------------------------------------- | ------------------------------------------------------------ |
| `python main.py`                                                                | Run all countries in config and resume progress              |
| `python main.py --country AU`                                                   | Run Australia only                                           |
| `python main.py --country US,UK`                                                | Run US + UK only                                             |
| `python main.py --country SG`                                                   | Run Singapore only (same for IE, NL, DK, SE, BE, FI)         |
| `python main.py --country AU --start-from "Cairns, QLD"`                        | Start at that city                                           |
| `python main.py --country AU --stop-at "Townsville, QLD"`                       | Stop after that city                                         |
| `python main.py --country AU --start-from "Cairns, QLD" --stop-at "Darwin, NT"` | Run a city window                                            |
| `python main.py --reset-progress`                                               | Clear search progress for all countries, keeping lead sheets |
| `python main.py --country AU --reset-progress`                                  | Clear AU progress only                                       |
| `python main.py --clean-start`                                                  | Clear progress + stats + all country lead sheets, then run   |
| `python main.py --country AU --clean-start`                                     | Clear AU leads/progress, then run AU                         |
| `python main.py --dry-run`                                                      | Print jobs only, without opening the browser                 |
| `python main.py --headless`                                                     | Run browser hidden                                           |
| `python main.py --workers 1`                                                    | Override worker count                                        |
| `python main.py -v`                                                             | Enable extra debug logs                                      |

**Excel tip:** If an Excel file is already open, the bot can still run. Close Excel later so the file can update.

---

## 5. Output Files

Output base names are configured in `config.json` → `output`.

| Country | CSV                        | Excel                       |
| ------- | -------------------------- | --------------------------- |
| US      | `google_maps_leads_US.csv` | `google_maps_leads_US.xlsx` |
| CA      | `google_maps_leads_CA.csv` | `google_maps_leads_CA.xlsx` |
| UK      | `google_maps_leads_UK.csv` | `google_maps_leads_UK.xlsx` |
| AU      | `google_maps_leads_AU.csv` | `google_maps_leads_AU.xlsx` |
| IE      | `google_maps_leads_IE.csv` | `google_maps_leads_IE.xlsx` |
| NL      | `google_maps_leads_NL.csv` | `google_maps_leads_NL.xlsx` |
| DK      | `google_maps_leads_DK.csv` | `google_maps_leads_DK.xlsx` |
| SE      | `google_maps_leads_SE.csv` | `google_maps_leads_SE.xlsx` |
| BE      | `google_maps_leads_BE.csv` | `google_maps_leads_BE.xlsx` |
| FI      | `google_maps_leads_FI.csv` | `google_maps_leads_FI.xlsx` |
| SG      | `google_maps_leads_SG.csv` | `google_maps_leads_SG.xlsx` |

Each country has its own independent files.

Running:

```bash
python main.py --country AU
```

only writes to the **AU** files.

---

## 6. Configuration

Configuration is managed through `config.json`.

### Active Countries

```json
"countries": ["US", "CA", "UK", "AU", "IE", "NL", "DK", "SE", "BE", "FI", "SG"]
```

These are the available markets.

For day-to-day runs, prefer:

```bash
python main.py --country AU
```

This does **not** require editing `config.json`.

---

### Keywords

`keywords.json` holds the English keywords used for US, CA, UK, AU, IE and SG.

NL, DK, SE, FI and BE never search English: each has its own list, `keywords.NL.json`, `keywords.DK.json`, `keywords.SE.json`, `keywords.FI.json` and `keywords.BE.json` (BE uses Dutch). Every file is the `keywords.json` list translated, in the same order. When you add a keyword to `keywords.json`, add its translation at the same position in all five files, otherwise the run stops with an error.


### Per-Country Settings

Each country can have its own settings:

| Setting               | Meaning                              |
| --------------------- | ------------------------------------ |
| `location_file`       | City list CSV for that country       |
| `keywords`            | Search niches for that country       |
| `location_tier_order` | City-size processing order           |
| `location_tier_rules` | Population ranges for each city tier |
| `filters`             | Lead filtering rules                 |

Example:

```json
"AU": {
  "location_file": "data/au_locations.csv",
  "keywords": [
    "Pressure washing",
    "Car detailing"
  ],
  "location_tier_order": [
    "medium",
    "large",
    "small"
  ],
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

Filters can be changed independently for each country.

For example, to allow businesses with websites in the UK:

```json
"require_no_website": false
```

under:

```text
UK.filters
```

---

## 7. Shared Scraper & Output Settings

The shared configuration includes:

* `scraper` → workers, delays, headless mode, retries
* `output` → base file names and email templates (`email_template`)

Both templates are filled per lead and written as separate sheet columns.

Supported email template placeholders:

```text
[Company Name]
[business type]
[city]
[X]
[x]
```

---

## 8. City Size Tiers

City population tiers are defined with three simple ranges:

```json
"location_tier_rules": {
  "small": "5000-49999",
  "medium": "50000-249999",
  "large": "250000+"
}
```

| Tier     |     Population |
| -------- | -------------: |
| `small`  |   5,000–49,999 |
| `medium` | 50,000–249,999 |
| `large`  |       250,000+ |

The `+` means there is no upper limit.

### Processing Order

Use `location_tier_order` to control which tiers are processed.

```json
["small", "medium", "large"]
```

Small towns first.

```json
["large", "medium"]
```

Large cities first and small towns are skipped.

---

## 9. Recommended Daily Use

### 1. Keep all countries configured

```json
"countries": ["US", "CA", "UK", "AU", "IE", "NL", "DK", "SE", "BE", "FI", "SG"]
```

### 2. Run one market at a time

```bash
python main.py --country US
```

### 3. Stop anytime

Press:

```text
Ctrl+C
```

### 4. Resume

Run the same command again:

```bash
python main.py --country US
```

### 5. Open the country's output file

For example:

```text
google_maps_leads_US.xlsx
```

---

## 10. Run Specific Countries

Run all configured countries:

```bash
python main.py
```

Run one country only:

```bash
python main.py --country US
```

```bash
python main.py --country CA
```

```bash
python main.py --country UK
```

```bash
python main.py --country AU
```

```bash
python main.py --country IE
```

```bash
python main.py --country NL
```

```bash
python main.py --country DK
```

```bash
python main.py --country SE
```

```bash
python main.py --country BE
```

```bash
python main.py --country FI
```

```bash
python main.py --country SG
```

Run multiple countries:

```bash
python main.py --country AU,CA
```

Running a specific country does **not**:

* Edit `config.json`
* Delete other countries' leads
* Restart other countries

---

## 11. Fresh Start Options

### Reset Search Progress Only

Keeps existing leads:

```bash
python main.py --country US --reset-progress
```

```bash
python main.py --country CA --reset-progress
```

```bash
python main.py --country UK --reset-progress
```

```bash
python main.py --country AU --reset-progress
```

```bash
python main.py --country IE --reset-progress
```

```bash
python main.py --country NL --reset-progress
```

```bash
python main.py --country DK --reset-progress
```

```bash
python main.py --country SE --reset-progress
```

```bash
python main.py --country BE --reset-progress
```

```bash
python main.py --country FI --reset-progress
```

```bash
python main.py --country SG --reset-progress
```

---

### Clean Start for a Country

Wipes that country's leads and progress, then starts scraping again:

```bash
python main.py --country US --clean-start
```

```bash
python main.py --country CA --clean-start
```

```bash
python main.py --country UK --clean-start
```

```bash
python main.py --country AU --clean-start
```

```bash
python main.py --country IE --clean-start
```

```bash
python main.py --country NL --clean-start
```

```bash
python main.py --country DK --clean-start
```

```bash
python main.py --country SE --clean-start
```

```bash
python main.py --country BE --clean-start
```

```bash
python main.py --country FI --clean-start
```

```bash
python main.py --country SG --clean-start
```

---

### Clean Start for Everything

Wipes progress, stats, and all country lead sheets:

```bash
python main.py --clean-start
```

---

## Project

**Repository:** `google-map-lead-scraper-bot`





# removal template only.
# "email_template": "Hi [Company Name] — checked your [city] Google listing: [X] reviews at [x]★. A few low-star reviews are likely hurting trust and costing you calls. Want me to check which ones can be actioned?"

# "email_template": "Hi [Company Name] — checked your [city] Google listing: [X] reviews at [x]★. A few low-star reviews and weak profile setup are likely cutting your calls. Can I send you a quick free audit?"

# if reply yes
# Sure — 2 main gaps: 1) low-star reviews hurting trust 2) weak Google profile setup. We can help with review removal/management + profile optimize.