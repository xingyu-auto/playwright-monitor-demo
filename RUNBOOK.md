# Operator Runbook — Playwright Price & Stock Monitor

This plain-language guide explains how to install, run, customize, schedule, and troubleshoot the monitor. No software engineering background is required for day-to-day operation.

---

## 1. Install and Run the Built-In Demo

Use **Python 3.11 or later** and run all commands from the repository root. Setup installs the Python dependencies and Playwright's Chromium browser. Once installed, the two-round demo runs completely offline.

```bash
# 1. Create and activate a virtual environment
python -m venv .venv
# Windows (PowerShell):
.venv\Scripts\Activate.ps1
# macOS / Linux:
source .venv/bin/activate

# 2. Install the package and Playwright Chromium
pip install -e .
playwright install chromium   # On Linux, add --with-deps if system libs are missing

# 3. Run the two-round offline demo
monitor demo
```

On supported Linux systems, installing browser system dependencies may require administrator access. If the Chromium download is unavailable in your environment and Google Chrome or Microsoft Edge is already installed, set `MONITOR_BROWSER_CHANNEL=chrome` (or `msedge`) before running `monitor`. See [Playwright browser installation](https://playwright.dev/python/docs/browsers).

Each `monitor demo` invocation resets the demo baseline in `output/state/`, runs Round 1 and Round 2 against the built-in simulated storefront, and prints the output directory path for both rounds.

---

## 2. Read the Output Workbook

For daily human review, open **`report.xlsx`** (or preview the pre-generated [Round 2 sample workbook](samples/report.xlsx)):

- **Summary**: Executive KPI banner (`Total Checked = Collected + Failed / Skipped`, plus `Price / Stock Changes` and `Circuit-Broken Sites`) and a grouped status breakdown where zero-count rows are muted.
- **Results**: Full item table with color-coded rows (red = price up, green = price down, orange = out of stock, yellow/gray = issues). Dark-blue headers mark business columns; muted slate-blue headers mark technical diagnostic columns.
- **Alerts**: Actionable items sorted by priority (site circuit opens → access/network blocks → page/data issues → price/stock changes), with a plain-English **`recommended_action`** column.

Each run writes a dedicated timestamped folder under `output/runs/` containing:
- `report.xlsx` — Primary workbook for business review.
- `results.csv` — UTF-8 BOM flat file for ERP/BI import.
- `summary.json` — Machine-readable completion marker and exact counts for downstream automation.
- `run.log` — Structured step-by-step execution log (`[STEP]`, `[WARN]`, `[ERROR]`).
- `screenshots/` — Full-page evidence screenshots for actionable failures (e.g., [samples/screenshots/](samples/screenshots/)).

Unsuccessful checks never overwrite the previous successful baseline, so historical comparisons remain accurate.

---

## 3. Monitor Your Own Target List

Start from [data/targets_live.csv](data/targets_live.csv) (5-item practice storefront) or [data/targets_practice_sites.csv](data/targets_practice_sites.csv) (8 public practice storefronts and sandboxes). Save your CSV as **UTF-8**. Before monitoring any commercial website, confirm site terms, client authorization, and whether an official API/export is available.

### Required CSV Columns

| Column | Required | Description |
| --- | --- | --- |
| `sku_id` | Yes | Unique product identifier (case-insensitive uniqueness enforced). |
| `name` | Yes | Human-readable product name. |
| `site_group` | Yes | Site grouping key used for polite intervals and per-site circuit breaking. |
| `url` | Yes | Target product URL (`http://` or `https://`). |
| `expected_currency` | Yes | ISO 4217 code (`USD`, `GBP`, `EUR`, etc.). Mismatches raise `PARSE_ERROR`. |
| `price_selector` | Yes | CSS selector that uniquely matches the price element on the page. |
| `stock_selector` | No | Optional CSS selector for stock status; leave blank to record `UNKNOWN`. |

### Run Command

With the virtual environment activated:

```bash
monitor run --config data/targets_live.csv --mode live --out-root output/books/runs --state-dir output/books/state
```

Keep the same `--state-dir` across runs of the same CSV list so the tool can compare against the previous baseline. Use a separate `--state-dir` for unrelated lists.

---

## 4. Exit Codes & Status Reference

### Process Exit Codes

| Exit Code | Meaning |
| --- | --- |
| `0` | Run completed normally (individual targets may still have failed or been skipped). |
| `1` | Target CSV configuration rejected before launching the browser (check stderr for line numbers). |
| `2` | Another run for the same mode and state directory already holds the OS file lock. |
| `3` | Run-level fatal error (browser launch failure, unwritable output directory, or report/baseline write error). |

### Item Status Codes

| Status | What It Means & What to Check |
| --- | --- |
| `OK` | Price collected and validated. Check `stock_state` for inventory status. |
| `OUT_OF_STOCK` | Page explicitly indicated unavailability (price is optional). |
| `PARSE_ERROR` | Page loaded, but price was missing, ambiguous, unparseable, or currency mismatched. Check the saved screenshot and CSS selector. |
| `NOT_FOUND` | HTTP 404/410 — product page moved or discontinued. |
| `NETWORK_ERROR` | Navigation timeout, connection failure, or HTTP 5xx after retries. |
| `RATE_LIMITED` | HTTP 429 after retries or `Retry-After` exceeded cap; site group paused for this run. |
| `AUTH_REQUIRED` | HTTP 401, login redirect, or login form detected; site group paused. |
| `ACCESS_DENIED` | Hard 403 refusal or regional block; site group paused. |
| `BLOCKED_CHALLENGE` | Bot challenge or HTTP 200 soft block detected; screenshot saved and site group paused. |
| `SKIPPED_CIRCUIT_OPEN` | Not visited because an earlier item tripped the circuit breaker for this `site_group`. |

---

## 5. 4-Step Compliance Checklist When a Site Limits or Blocks Access

This tool intentionally does **not** bypass CAPTCHAs or anti-bot challenges. If a site returns `RATE_LIMITED`, `ACCESS_DENIED`, `AUTH_REQUIRED`, or `BLOCKED_CHALLENGE`:

1. **Inspect Evidence**: Check `Alerts`, `error_detail`, `final_url`, and the saved screenshot in `screenshots/`.
2. **Reduce Frequency**: For `RATE_LIMITED`, run less often (widen the schedule) before the next scheduled run.
3. **Verify Access Policy**: Confirm that automated access is permitted under the target site's terms.
4. **Use Official Channels**: Request an official API, data feed, or authorized CSV export from the supplier where available.

> **Spreadsheet Safety Note**: `results.csv` applies OWASP formula-injection prefixing (`'`) to text cells starting with `= + - @ \t \r`. Because CSV import rules vary across spreadsheet applications, use `report.xlsx` (which stores external text explicitly as string cells) for manual review. See [OWASP CSV Injection](https://community.owasp.org/attacks/CSV_Injection).

---

## 6. Schedule Unattended Runs

### Windows Task Scheduler

1. Create a task with action **Start a program**.
2. Set **Program/script** to the full path of `.venv\Scripts\monitor.exe`.
3. Set **Add arguments** to:
   `run --config data/targets_live.csv --mode live --out-root output/books/runs --state-dir output/books/state`
4. Set **Start in** to the full repository root path.
5. Test the task under the exact service/user account that will run it to confirm access to Python, the Playwright browser cache, and the output directory.

### Linux `crontab`

Run daily at 08:00 (replace `/path/to/repository` with your actual checkout path):

```cron
0 8 * * * cd "/path/to/repository" && .venv/bin/monitor run --config data/targets_live.csv --mode live --out-root output/books/runs --state-dir output/books/state
```
