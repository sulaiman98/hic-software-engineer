# HIC Software Engineer — Take-Home Assignment

Extract health data from DHIS2, serve it through a REST API, and display it in a lightweight interface.

> Work in progress.

## Repository layout

| Path | Contents |
|------|----------|
| `task1/` | DHIS2 extraction service (`extract.py`), `schema.sql`, sample extracted data |
| `task2/api/` | FastAPI app and `tests/` |
| `task3/` | Interface code and screenshot |
| `.env.example` | Required environment variables with placeholder values |

## Setup

Requires Python 3.10 or newer.

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements-dev.txt   # runtime deps + pytest, ruff, mypy
cp .env.example .env                  # then fill in the DHIS2 credentials
```

Dependencies are pinned to the versions the project was tested with. `requirements.txt` holds only what is needed to run it. FastAPI and uvicorn are pinned to the last releases that still support Python 3.10.

Code checks (configured in `pyproject.toml`):

```bash
python -m pytest        # tests
ruff check . && ruff format --check .   # lint + formatting
mypy task1/extract.py   # type check
```

## Task 1 — DHIS2 data extraction

```bash
python task1/extract.py      # from the repo root, with .env filled in
python -m pytest             # offline tests, no network needed
```

The run takes about 5 seconds. It creates `hic.db` (SQLite), saves the raw API responses to `task1/data/raw/`, writes every value to `task1/data/sample_data_values.csv`, and prints a summary of any month that was incomplete. Exit code: `0` success, `1` some months failed (run again to fill them), `2` could not start (bad credentials, wrong URL, server down).

### What it extracts
Monthly values for the 13 districts of the Sierra Leone demo database, **December 2025 to November 2026**:

| Key | DHIS2 data element | Programme area | Reported on (data set) |
|-----|--------------------|----------------|------------------------|
| `malaria` | Rapid diagnostic test for Malaria positive | Malaria | Morbidity |
| `anc1` | ANC 1st visit | Maternal health | Reproductive Health |
| `penta3` | Penta3 doses given | Immunisation | Child Health |

All three are counts with aggregation type SUM, so a national figure is the sum of the districts (checked against DHIS2's own national total). For each month it also stores the DHIS2 **reporting rate** of those three data sets per district (the % of facilities that submitted the form), which Task 2 uses for completeness.

A fixed window, not DHIS2's rolling `LAST_12_MONTHS`, keeps runs reproducible. It is configurable with `EXTRACT_START_PERIOD` and `EXTRACT_MONTHS`.

### How it works
1. Apply `task1/schema.sql` (all `CREATE ... IF NOT EXISTS`).
2. Look up the three data elements in `/api/dataElements` to get their names, codes and monthly data set.
3. Fetch the national unit and its districts from `/api/organisationUnits`, page by page.
4. For each month, make one `/api/analytics` request for the values and one for the reporting rates, and upsert the rows.
5. Record what each month returned in `extraction_log` (`ok`, `partial`, `empty` or `failed`), then export the CSV.

### Schema
`indicators`, `org_units`, `data_values`, `reporting_rates`, `extraction_log`, and `flags` (written by Task 2). See [`task1/schema.sql`](task1/schema.sql). Each value is unique on `(indicator, district, month)`, and loads use `INSERT ... ON CONFLICT DO UPDATE`, so **re-running never duplicates data**. It refreshes values that DHIS2 has corrected.

### Pagination
- **Metadata endpoints are paged.** `/api/organisationUnits` and `/api/dataElements` return a `pager`. The extractor follows `pageCount` until every page is fetched, and warns if the number of items differs from `pager.total`. Org units are fetched 5 per page on purpose, so the 14 units span 3 pages and paging is exercised on every run.
- **Aggregate analytics is not paged on this server (DHIS2 2.44).** `paging=true&page=2&pageSize=50` is ignored and every row comes back in one response. The extractor asks for one month per request so responses stay small, and it still merges extra pages if a server ever returns `metaData.pager`. This is covered by a unit test.

### Error handling
| Situation | Behaviour |
|-----------|-----------|
| Server unreachable, timeout, HTTP 5xx or 429 | Retried with exponential backoff (2 s, 4 s), 3 attempts in total by default |
| HTTP 401/403 (bad credentials) | Stops at once. Retrying cannot help and could lock the account |
| Bad or missing environment variable | Stops before any request with a clear message; exit code 2 |
| Other 4xx, or a redirect to the login page | Not retried. The month is logged as `failed` with DHIS2's own error message; at start-up, the run stops |
| HTTP 409 "Please ensure analytics job was run" | Happens while the demo server rebuilds its analytics tables after a reset (seen during development). Every month fails, data already stored is kept, exit code 1. Wait and run again |
| A month still failing after retries | Logged as `failed`; the other months continue; exit code 1 |
| A month with no data | Logged as `empty` with a warning, not treated as an error (e.g. Penta3 for Oct and Nov 2026) |
| Some districts missing | Logged as `partial` with "n of 13 districts reported" |
| Non-numeric value, or a row for an unknown org unit | Skipped with a warning |

### Results of the reference run (2 Dec 2026)
421 values (malaria 147, anc1 148, penta3 126) and 468 reporting rates. Incomplete months: December 2025, October and November 2026 (partial), plus Penta3 empty for October and November 2026.

### A DHIS2 quirk found along the way
On this 2.44 development build, a **paged** `/api/organisationUnits` request that asks for `parent[id]` silently omits the national unit, because it has no parent. The pager still says `total: 14` but only 13 units come back. The extractor asks for `path` instead (`/ImspTQPwCqd/O6uvpzGd5pu`) and takes the parent from it. The `pager.total` cross-check exists so this kind of silent loss is noticed.

## Task 2 — REST API
_TODO_

## Task 3 — Interface
_TODO_

## Design decisions
- **httpx** rather than requests: built-in timeouts, and `MockTransport` lets the tests replace DHIS2 with a fake server, with no network and no extra mocking library.
- **SQLite through Python's built-in `sqlite3`**: the reviewer needs nothing installed. The schema is plain SQL; moving to PostgreSQL would only need the `extraction_log`/`flags` ids changed to `SERIAL`.
- **DHIS2 UIDs as primary keys**: every row traces back to the source system.
- **One request per month** instead of one large request: small responses, and one bad month cannot spoil the rest.

## Known limitations
- Only district level (and the national root) is stored. Chiefdom and facility levels are not extracted.
- Values are as fresh as the DHIS2 analytics tables, which the server rebuilds on its own schedule.
- The demo server is shared and reset from time to time, so numbers can change between runs, and analytics is unavailable (HTTP 409) while it rebuilds. The raw responses and CSV of the reference run are kept in `task1/data/` for that reason.
- Months are run one after another. With many indicators or levels, requests could be made concurrently.

## Use of AI tools
_DRAFT — edit into your own words:_ I used Claude (Anthropic) through Claude Code as a pair programmer: exploring the DHIS2 API, drafting the extractor, schema and tests, and checking the results against DHIS2's own totals. I reviewed, ran and tested all of the code, and made the design decisions (indicator choice, schema, error-handling policy) myself.
