# HIC Software Engineer — Take-Home Assignment

Extract health data from DHIS2, serve it through a REST API, and display it in a lightweight interface.

> Work in progress.

## Repository layout

| Path | Contents |
|------|----------|
| `task1/` | DHIS2 extraction service (`extract.py`), `schema.sql`, sample extracted data |
| `task2/api/` | FastAPI app: `main.py` builds the app, `routes.py` endpoints, `db.py` SQL, `schemas.py` models; `tests/` |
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
mypy task1/extract.py task2/api   # type check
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

```bash
python task1/extract.py                      # builds hic.db, if not done already
uvicorn task2.api.main:app --reload          # from the repo root
```

Interactive documentation with a "Try it out" button for every endpoint: **http://127.0.0.1:8000/docs**. The API reads the database named by `DATABASE_URL`, the same variable Task 1 uses. Built with FastAPI. The endpoints are in `task2/api/routes.py`, input is validated by Pydantic models in `schemas.py`, and all SQL is in `db.py`. `main.py` only builds the app.

### Endpoints
| Endpoint | Returns |
|----------|---------|
| `GET /indicators` | Key, name, code and programme area of each indicator |
| `GET /data?indicator=&period=&level=` | Values for one indicator and month, per `district` (default) or `national` |
| `GET /completeness?period=` | Per district: the % of the indicators that were reported, which ones are missing, and DHIS2's reporting rates |
| `POST /flag` | Stores a data-quality flag `{district, indicator, period, reason}` in the `flags` table |

- **`indicator`** accepts the short key (`malaria`), the DHIS2 name, code or UID, ignoring case. **`district`** accepts the name (`Bo`) or UID.
- **`period`** (YYYYMM) is optional on `/data` and `/completeness`. Without it they use the most recent month with data, which is what the Task 3 interface needs. The response always says which month was used.
- **The national value is the sum of the districts that reported.** That is correct for these three counts, but a total with districts missing is an undercount. So every `/data` response includes `districts_reported`, `districts_expected` and `missing_districts`.

### Status codes
| Situation | Code | Example |
|-----------|------|---------|
| Read succeeded | 200 | `GET /indicators` |
| Flag stored | 201 | `POST /flag` |
| Badly formed input | 422 | `period=2026-11`, `level=province`, a blank `reason` |
| Well-formed, but names something we do not have | 404 | `indicator=dengue`, `district=Atlantis`, a month never extracted |
| Database file missing | 503 | `hic.db` not built yet; the message says to run the extractor |
| Month extracted, but nothing reported | 200, empty `values` | `indicator=penta3&period=202611` |

The last row is deliberate. "No district reported Penta3 in November" is a real answer. "We never extracted that month" is a different situation. Task 1's `extraction_log` lets the API tell the two apart. Errors use FastAPI's usual shape, `{"detail": ...}`.

### Completeness vs reporting rate
- **Completeness** (what the brief asks for) = reported ÷ expected × 100. *Expected* is one value per indicator per district, so 3. *Reported* is how many of them have a value that month. `missing` lists which indicators did not come in, so a district team knows what to follow up.
- **Reporting rate** is DHIS2's own measure: the % of *facilities* in the district that submitted the form. It is included per data set as extra context. A district can have 100% completeness (every indicator has a value) while only 80% of its facilities reported, so the value itself may be low.
- In **November 2026** no district reported Penta3, so every district shows 66.7%. That is what the source data says, not a bug.

### curl examples
```bash
curl http://127.0.0.1:8000/indicators

curl "http://127.0.0.1:8000/data?indicator=malaria&period=202611"
curl "http://127.0.0.1:8000/data?indicator=malaria&period=202611&level=national"
curl "http://127.0.0.1:8000/data?indicator=penta3"            # latest month with Penta3 data

curl "http://127.0.0.1:8000/completeness?period=202611"

curl -X POST http://127.0.0.1:8000/flag \
  -H "Content-Type: application/json" \
  -d '{"district": "Kono", "indicator": "malaria", "period": "202611", "reason": "No malaria data for November"}'

# Error cases
curl "http://127.0.0.1:8000/data?indicator=dengue&period=202611"     # 404, lists valid keys
curl "http://127.0.0.1:8000/data?indicator=malaria&period=2026-11"   # 422, bad period format
curl "http://127.0.0.1:8000/data?indicator=malaria&period=202701"    # 404, month not extracted
```

Example: national malaria total for November 2026, from the reference run:
```json
{"indicator": "malaria", "indicator_name": "Rapid diagnostic test for Malaria positive",
 "period": "202611", "level": "national",
 "values": [{"org_unit": "Sierra Leone", "org_unit_id": "ImspTQPwCqd", "value": 51079}],
 "districts_reported": 10, "districts_expected": 13,
 "missing_districts": ["Bonthe", "Koinadugu", "Kono"]}
```

### Tests
`python -m pytest task2` runs 35 tests: the happy path and the error cases for every endpoint. `conftest.py` builds a temporary database from the real `task1/schema.sql` with a small fixture (3 districts, 2 indicators, one district missing a value), and points the app at it through FastAPI's `dependency_overrides`. The tests never touch `hic.db` and need no network.

## Task 3 — Interface
_TODO_

## Design decisions
- **httpx** rather than requests: built-in timeouts, and `MockTransport` lets the tests replace DHIS2 with a fake server, with no network and no extra mocking library.
- **SQLite through Python's built-in `sqlite3`**: the reviewer needs nothing installed. The schema is plain SQL; moving to PostgreSQL would only need the `extraction_log`/`flags` ids changed to `SERIAL`.
- **DHIS2 UIDs as primary keys**: every row traces back to the source system.
- **One request per month** instead of one large request: small responses, and one bad month cannot spoil the rest.
- **FastAPI with plain SQL, no ORM**: six small tables and a handful of queries. Readable SQL in one file (`db.py`) is easier to review than ORM models. FastAPI gives input validation, correct 422s and the `/docs` page for free.
- **One SQLite connection per request**, opened read-write without permission to create the file. A wrong path gives a clear 503, not a silently empty database.

## Known limitations
- Only district level (and the national root) is stored. Chiefdom and facility levels are not extracted.
- Values are as fresh as the DHIS2 analytics tables, which the server rebuilds on its own schedule.
- The demo server is shared and reset from time to time, so numbers can change between runs, and analytics is unavailable (HTTP 409) while it rebuilds. The raw responses and CSV of the reference run are kept in `task1/data/` for that reason.
- Months are run one after another. With many indicators or levels, requests could be made concurrently.
- The API has no authentication. Anyone who can reach it can add flags. In production, `POST /flag` would need a user identity, which would also be stored with each flag.
- Flags can be created but not yet listed, updated or resolved through the API.

## Use of AI tools
_DRAFT — edit into your own words:_ I used Claude (Anthropic) through Claude Code as a pair programmer: exploring the DHIS2 API, drafting the extractor, schema and tests, and checking the results against DHIS2's own totals. I reviewed, ran and tested all of the code, and made the design decisions (indicator choice, schema, error-handling policy) myself.
