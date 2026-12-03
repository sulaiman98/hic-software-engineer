# HIC Software Engineer — Take-Home Assignment

Extracts monthly district health data from DHIS2 into SQLite (Task 1), serves it through a REST API (Task 2), and shows it on a web dashboard (Task 3).

![Health Intelligence District Dashboard: malaria, November 2026](task3/screenshot-readme.png)

| Task | What it does | Run |
|------|--------------|-----|
| 1. Extraction | 3 indicators × 13 districts × 12 months from DHIS2 into SQLite | `python task1/extract.py` |
| 2. API | `/indicators`, `/data`, `/completeness`, `POST /flag` | `uvicorn task2.api.main:app` |
| 3. Interface | Dashboard at `/`, served by the same app (Option A) | same as Task 2 |

## Tech stack

| Area | Choice | Why |
|------|--------|-----|
| Language | Python 3.10+ | One language for extraction and API |
| HTTP client | httpx | Timeouts built in; `MockTransport` fakes DHIS2 in tests |
| Database | SQLite via `sqlite3`, plain SQL | Nothing to install; schema ports to PostgreSQL |
| API | FastAPI, Pydantic, uvicorn | Input validation, correct 422s and `/docs` for free |
| Frontend | HTML, CSS, JavaScript | One screen: no framework, no build step |
| Tests | pytest, FastAPI `TestClient` | Offline: no network or credentials needed |
| Quality | ruff (lint, format), mypy | Configured in `pyproject.toml` |
| Config | python-dotenv | Settings and credentials in `.env`, never in code |

## Project structure

```
.
├── task1/
│   ├── extract.py                # DHIS2 → SQLite extractor (one command)
│   ├── schema.sql                # all tables, used by Tasks 1 and 2
│   ├── data/
│   │   ├── raw/                  # raw DHIS2 responses from the reference run
│   │   └── sample_data_values.csv
│   └── tests/test_extract.py     # 28 tests
├── task2/api/
│   ├── main.py                   # builds the app, serves the Task 3 page
│   ├── routes.py                 # the 4 endpoints
│   ├── db.py                     # database connection and all SQL
│   ├── schemas.py                # Pydantic request/response models
│   └── tests/                    # 36 tests on a temporary database
├── task3/
│   ├── frontend/                 # index.html, style.css, app.js
│   ├── screenshot-readme.png     # shown above
│   └── screenshot.png, screenshot-dark.png   # full page, light and dark
├── .env.example                  # settings to copy into .env
├── requirements.txt              # runtime dependencies (pinned)
├── requirements-dev.txt          # + pytest, ruff, mypy
└── pyproject.toml                # ruff, pytest and mypy settings
```

## Setup

Requires **Python 3.10 or newer**. Run every command from the repository root.

**macOS / Linux**
```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements-dev.txt
cp .env.example .env                 # then fill in the DHIS2 credentials
python task1/extract.py              # builds hic.db (about 5 seconds)
uvicorn task2.api.main:app           # API + dashboard
```

**Windows (PowerShell)**
```powershell
py -m venv .venv
.venv\Scripts\Activate.ps1           # if blocked: Set-ExecutionPolicy -Scope CurrentUser RemoteSigned
pip install -r requirements-dev.txt
copy .env.example .env               # then fill in the DHIS2 credentials
python task1\extract.py
uvicorn task2.api.main:app
```

Open **http://127.0.0.1:8000/** for the dashboard and **http://127.0.0.1:8000/docs** for the interactive API docs. If port 8000 is busy, add `--port 8010`.

**Settings (`.env`).** Required: `DHIS2_BASE_URL`, `DHIS2_USERNAME`, `DHIS2_PASSWORD`. Optional, with defaults: `DHIS2_TIMEOUT` (60 s), `DHIS2_MAX_RETRIES` (3), `EXTRACT_START_PERIOD` (202512), `EXTRACT_MONTHS` (12), `DATABASE_URL` (`sqlite:///hic.db`).

**Tests and checks** (no network or credentials needed):
```bash
python -m pytest                          # 64 tests
ruff check . && ruff format --check .     # lint and formatting
mypy task1/extract.py task2/api           # type check
```

Dependencies are pinned to the tested versions. FastAPI and uvicorn are pinned to their last releases that support Python 3.10.

## Task 1 — DHIS2 extraction

Extracts **December 2025 to November 2026** for the 13 districts of the Sierra Leone demo database:

| Key | DHIS2 data element | Programme area | Data set |
|-----|--------------------|----------------|----------|
| `malaria` | Rapid diagnostic test for Malaria positive | Malaria | Morbidity |
| `anc1` | ANC 1st visit | Maternal health | Reproductive Health |
| `penta3` | Penta3 doses given | Immunisation | Child Health |

It also stores each data set's **reporting rate** per district (the % of facilities that submitted the form).

**How it works**
1. Apply `schema.sql`. Every statement is `CREATE ... IF NOT EXISTS`.
2. Fetch the indicators' metadata and the org units (national + 13 districts), page by page.
3. For each month, make one analytics request for the values and one for the reporting rates, then upsert the rows.
4. Log each month in `extraction_log` as `ok`, `partial`, `empty` or `failed`. Save the raw responses and export the CSV.

Exit codes: `0` success · `1` some months failed (run again) · `2` could not start (configuration, credentials, URL).

**Key choices**
- **Re-running is safe.** Each value is unique on (indicator, district, month), and loads use `INSERT ... ON CONFLICT DO UPDATE`. A re-run updates values in place and never duplicates them.
- **Fixed 12-month window**, not DHIS2's rolling `LAST_12_MONTHS`, so runs are reproducible. It can be changed in `.env`.
- **DHIS2 UIDs are the primary keys**, so every row traces back to the source.
- **Pagination.** Metadata endpoints are paged: the extractor follows `pageCount` and warns if the item count differs from `pager.total`. Org units are fetched 5 per page on purpose, so paging runs on every extraction. Aggregate analytics is *not* paged on DHIS2 2.44 (paging parameters are ignored), so the extractor asks for one month per request. It would still merge pages if a server returned them; a test covers this.

**Error handling**

| Situation | Behaviour |
|-----------|-----------|
| Timeout, unreachable server, HTTP 5xx or 429 | Retried with exponential backoff (2 s, 4 s); 3 attempts by default |
| HTTP 401/403 | Stops at once: retrying can't help and could lock the account |
| Other 4xx, or a redirect to the login page | Not retried; the month is logged `failed` with DHIS2's message |
| HTTP 409 while the demo rebuilds analytics | Months fail, stored data is kept, exit code 1: wait and re-run |
| A month that still fails | Logged `failed`; other months continue; exit code 1 |
| Month with no data / some districts missing | Logged `empty` / `partial` with a warning, not treated as an error |
| Bad value or unknown org unit in a row | Row skipped with a warning |
| Missing or invalid setting | Stops before any request; exit code 2 |

**Results** (live run, 3 Dec 2026): 421 values (malaria 147, anc1 148, penta3 126) and 468 reporting rates. Dec 2025 and Oct–Nov 2026 are partial, and Penta3 has no data for Oct–Nov 2026.

**DHIS2 quirk found:** on this 2.44 build, a paged `/api/organisationUnits` request that asks for `parent[id]` silently drops the national unit. The pager says 14 units, but only 13 come back. The extractor reads the parent from `path` instead. The `pager.total` check exists to catch this kind of silent loss.

## Task 2 — REST API

| Endpoint | Returns |
|----------|---------|
| `GET /indicators` | Key, name, code and programme area of each indicator |
| `GET /data?indicator=&period=&level=` | Values for one indicator and month, per `district` (default) or `national` |
| `GET /completeness?period=` | Per district: % of indicators reported, which are missing, DHIS2 reporting rates |
| `POST /flag` | Saves `{district, indicator, period, reason}` to the `flags` table |

**Key choices**
- **Flexible lookups.** `indicator` accepts the key (`malaria`), DHIS2 name, code or UID, ignoring case. `district` accepts the name or UID.
- **`period` (YYYYMM) is optional.** Without it, `/data` and `/completeness` use the latest month with data. The response always states the month used.
- **National = sum of reporting districts.** That is correct for these counts, but it undercounts when districts are missing. So every `/data` response includes `districts_reported`, `districts_expected` and `missing_districts`.
- **Completeness vs reporting rate.** *Completeness* (the brief's definition) is indicators reported ÷ indicators expected (3) per district. *Reporting rate* is DHIS2's % of facilities that submitted, included as context. In Nov 2026 every district is at 66.7% because no district reported Penta3. That is in the data, not a bug.
- **Layering:** `routes.py` handles HTTP, `db.py` holds all SQL (no ORM: six tables, a few readable queries), and `schemas.py` defines the JSON. Each request gets its own SQLite connection.

**Status codes**

| Code | When | Example |
|------|------|---------|
| 200 | Read succeeded | `GET /indicators` |
| 200, empty list | Month extracted, but nothing reported | `indicator=penta3&period=202611` |
| 201 | Flag saved | `POST /flag` |
| 404 | Well-formed, but unknown | `indicator=dengue`, `district=Atlantis`, a month never extracted |
| 422 | Badly formed input | `period=2026-11`, `level=province`, blank `reason` |
| 503 | Database not built yet | Message says to run `python task1/extract.py` |

"Nobody reported" (200) and "never extracted" (404) are different answers. `extraction_log` lets the API tell them apart. Errors use FastAPI's standard `{"detail": ...}` shape.

**curl examples** (on Windows use `curl.exe`, or the "Try it out" buttons in `/docs`)
```bash
curl http://127.0.0.1:8000/indicators
curl "http://127.0.0.1:8000/data?indicator=malaria&period=202611&level=national"
curl "http://127.0.0.1:8000/completeness?period=202611"
curl -X POST http://127.0.0.1:8000/flag -H "Content-Type: application/json" \
  -d '{"district": "Kono", "indicator": "malaria", "period": "202611", "reason": "No data for November"}'

curl "http://127.0.0.1:8000/data?indicator=dengue"                   # 404, lists valid keys
curl "http://127.0.0.1:8000/data?indicator=malaria&period=2026-11"   # 422, bad period format
```

Example response (national malaria, Nov 2026):
```json
{"indicator": "malaria", "indicator_name": "Rapid diagnostic test for Malaria positive",
 "period": "202611", "level": "national",
 "values": [{"org_unit": "Sierra Leone", "org_unit_id": "ImspTQPwCqd", "value": 51079}],
 "districts_reported": 10, "districts_expected": 13,
 "missing_districts": ["Bonthe", "Koinadugu", "Kono"]}
```

**Tests:** 36 tests cover the happy path and the error cases of every endpoint. They run on a temporary database built from the real `schema.sql` (swapped in with FastAPI's `dependency_overrides`), so they never touch `hic.db`.

## Task 3 — Dashboard (Option A)

Open **http://127.0.0.1:8000/** and pick an indicator. A link can open a chosen view: `/?indicator=malaria&theme=dark`.

- **Summary cards:** national total, districts reported, average completeness, districts below target.
- **District table:** value with a relative bar, completeness bar with a status label (green ≥ 80%, red below), and missing indicators. Sortable by district, value or completeness.
- **Light/dark toggle:** starts from the system setting and remembers the choice. The layout adapts to tablet and phone widths.

**Key choices**
- **Web page over CLI:** the users are programme managers, not developers. A colour-coded page needs nothing installed and can be shared as a link.
- **Plain HTML/CSS/JS, not React:** one screen in three files, so there's no Node and no build step. The layout follows the common admin-dashboard pattern (summary cards above a data table, as in shadcn/ui and Tremor), with hand-written CSS.
- **Served by the API app.** The page is mounted at `/` after the API routes, so one command runs everything and no CORS setup is needed. It reads data only through the API.
- **"Most recent period" = latest month with data for the selected indicator** (Nov 2026 for malaria and ANC, Sep 2026 for Penta3). The latest month overall would show Penta3 as an empty table. Completeness is fetched for that same month.
- **Every district is listed.** Districts that didn't report show *Not reported* instead of disappearing.
- **Colour is never the only signal.** Each status also says "Meets target" or "Below target", for colour-blind users. With 3 indicators, completeness can only be 0, 33, 67 or 100%, so green means all three were reported.
- **Safe rendering:** data is inserted with `textContent`, never `innerHTML`, so API data cannot run as script.

## Known limitations and next steps
- **Levels:** only district and national data is stored, not chiefdoms or facilities.
- **Shared demo server:** it is reset from time to time, so numbers can change, and analytics returns HTTP 409 while it rebuilds. The raw responses and CSV in `task1/data/` keep a copy of the reference run.
- **Sequential requests:** months are fetched one after another. With more indicators or levels, requests could run concurrently.
- **Flags:** the API has no authentication, so anyone who can reach it can add flags. Flags can be created but not listed or resolved. Production would need user accounts and a `GET /flags`.
- **Dashboard:** a month picker and trends over time would be natural next additions.

## Use of AI tools
I used Claude (Anthropic) through Claude Code as a pair programmer: exploring the DHIS2 API, drafting the extractor, schema and tests, and checking the results against DHIS2's own totals. I reviewed, ran and tested all of the code, and made the design decisions (indicator choice, schema, error-handling policy) myself.
