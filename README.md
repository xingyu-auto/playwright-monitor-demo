# Playwright Price & Stock Monitor

An unattended, production-oriented web price and stock monitoring tool built with **Python + Playwright**. It reads a plain CSV target list, checks each page in an isolated browser context, classifies real-world failures (layout drift, rate limits, login walls, soft blocks), protects target sites with a per-site circuit breaker, compares against historical baselines, and generates an executive-ready Excel workbook (`report.xlsx`) plus machine-readable outputs (`results.csv`, `summary.json`).

> **Why this exists**: Simple scraping scripts break silently when a site changes its layout, returns an HTTP 200 challenge page, or throttles requests. This tool treats web monitoring as a reliable data pipeline—never writing bogus `0.00` prices into your baseline and always leaving clear evidence (screenshots + structured logs) when human review is needed.

---

## Preview Sample Output

![Round 2 Executive Report Preview](samples/report_preview.png)

Watch the 75-second narrated HD walkthrough directly below:

https://github.com/user-attachments/assets/1775b691-0de5-4d2d-93a5-abe201768ac4

Or inspect the generated Round 2 artifacts directly:

- **[samples/report.xlsx](samples/report.xlsx)** — Complete 3-sheet workbook showing price increases (`+10.0%`), decreases (`-7.6%`), out-of-stock alerts, selector drift (`PARSE_ERROR`), HTTP 200 soft-block detection, and site circuit breaking.
- **[samples/screenshots/](samples/screenshots/)** — Automatically captured evidence screenshots referenced by the workbook.
- **[samples/demo.mp4](samples/demo.mp4)** — Downloadable copy of the walkthrough video.

---

## Key Engineering Highlights

- **CSV-Driven Maintenance**: Non-technical operators add or remove targets by editing a UTF-8 CSV file—no code changes required.
- **10-State Failure Classification**: Distinguishes `OK`, `OUT_OF_STOCK`, `PARSE_ERROR` (missing/ambiguous selector, unparseable price, currency mismatch), `NOT_FOUND`, `NETWORK_ERROR`, `RATE_LIMITED` and `ACCESS_DENIED` (including empty-body HTTP 429/403 responses), `AUTH_REQUIRED`, `BLOCKED_CHALLENGE` (including HTTP 200 soft blocks), and `SKIPPED_CIRCUIT_OPEN`.
- **Per-Site Circuit Breaker & Evidence Screenshots**: Stops hitting a site group immediately after a block/rate limit/auth failure and saves full-page screenshots for actionable failures.
- **Deterministic History Diff & Atomic Baseline**: Computes price deltas, percentage changes, and stock transitions (`PRICE_UP`, `PRICE_DOWN`, `WENT_OUT_OF_STOCK`, `BACK_IN_STOCK`) with `Decimal` arithmetic; updates the baseline atomically only after reports succeed.
- **Executive Excel + Automation Outputs**:
  - `report.xlsx` — **Summary** (KPI dashboard + grouped breakdown), **Results** (color-coded rows, business vs. diagnostic column headers, frozen panes & auto-filters), and **Alerts** (prioritized action list with plain-English `recommended_action`).
  - `results.csv` (OWASP formula-injection guarded), `summary.json` (completion marker & exact counts), and `run.log`.
- **Compliance-First Design**: Strictly **no** CAPTCHA solving, WAF bypass, or fingerprint spoofing. Blocks are detected, documented with screenshots, and escalated for human review or official API/export onboarding.

---

## Quick Start (60-Second Offline Demo)

Requires **Python 3.11+**. The package includes a built-in simulated B2B storefront (`monitor demo`) that runs two consecutive rounds locally with zero external dependencies.

```bash
# 1. Clone and enter the repository
git clone https://github.com/xingyu-auto/playwright-monitor-demo.git
cd playwright-monitor-demo

# 2. Create and activate a virtual environment
python -m venv .venv
# Windows (PowerShell):
.venv\Scripts\Activate.ps1
# macOS / Linux:
source .venv/bin/activate

# 3. Install the package and Chromium browser
pip install -e .
playwright install chromium   # On Linux, add --with-deps if system libs are missing

# 4. Run the offline two-round demo
monitor demo
```

> **Tip**: If Chromium download is restricted in your environment and Google Chrome or Microsoft Edge is already installed, set `MONITOR_BROWSER_CHANNEL=chrome` (or `msedge`) before running `monitor`.

### Run Against Public Practice & Sandbox Sites

With the virtual environment activated:

```bash
# 5-item practice storefront (Books to Scrape)
monitor run --config data/targets_live.csv --mode live

# 8 public scraping sandboxes & practice storefronts (multi-currency, login wall & selector edge cases)
monitor run --config data/targets_practice_sites.csv --mode live
```

> Before targeting any commercial website, always verify its terms of service, obtain client authorization, and check for an official API or data export first.

---

## Running Tests

The repository includes **406 offline automated tests** (zero external network dependency) covering price parsing, history diff rules, `Retry-After` handling, circuit breaker logic, browser integration routes, process locking, atomic baseline recovery, and Excel/CSV readback:

```bash
pip install -e ".[test]"
pytest
```

---

## Project Structure

```text
.
├── README.md                  # Project overview & quick start
├── RUNBOOK.md                 # Plain-language operator guide (setup, scheduling, troubleshooting)
├── pyproject.toml             # Package configuration & `monitor` CLI entry point
├── src/monitor/               # Core Python package (scraper, classifier, diff, circuit breaker, exporter, demo_site)
├── tests/                     # 406 offline automated tests (unit, browser integration, reliability, export readback)
├── data/                      # Sample CSV lists targeting public practice storefronts & sandboxes
└── samples/                   # Pre-generated demo video, Round 2 Excel report & evidence screenshots
```

---

## Documentation

- **[Operator Runbook (RUNBOOK.md)](RUNBOOK.md)** — Installation, CSV column rules, exit codes, status code playbook, 4-step compliance checklist for blocks/rate limits, and Windows Task Scheduler / Linux `cron` setup.

---

## License

MIT — see [LICENSE](LICENSE).
