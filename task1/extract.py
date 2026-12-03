"""DHIS2 extraction service (Task 1).

Pulls monthly, district-level values for three health indicators, plus the
reporting rate of the data set each one is reported on, from the DHIS2 API and
stores them in SQLite.

Run from the repository root:

    python task1/extract.py

Configuration comes from environment variables (see .env.example). Exit codes:
0 = success, 1 = finished but some months failed, 2 = could not run at all.
"""

from __future__ import annotations

import csv
import json
import logging
import os
import sqlite3
import sys
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import TypeVar

import httpx
from dotenv import load_dotenv

TASK_DIR = Path(__file__).resolve().parent
ROOT_DIR = TASK_DIR.parent
SCHEMA_FILE = TASK_DIR / "schema.sql"
RAW_DIR = TASK_DIR / "data" / "raw"
SAMPLE_CSV = TASK_DIR / "data" / "sample_data_values.csv"

log = logging.getLogger("extract")

N = TypeVar("N", int, float)

# The indicators to extract. Only the DHIS2 id, our short key and the programme
# area are fixed here; name, code and data set are read from DHIS2 at run time.
INDICATORS = [
    {"id": "wZwzzRnr9N4", "key": "malaria", "programme_area": "Malaria"},
    {"id": "fbfJHSPpUQD", "key": "anc1", "programme_area": "Maternal health"},
    {"id": "n6aMJNLdvep", "key": "penta3", "programme_area": "Immunisation"},
]

DISTRICT_LEVEL = 2
# Small on purpose: the 14 org units (1 national + 13 districts) then span
# 3 pages, so the pagination code runs on every extraction, not just in tests.
ORG_UNIT_PAGE_SIZE = 5


# --------------------------------------------------------------------------
# Configuration
# --------------------------------------------------------------------------


class ConfigError(Exception):
    """A missing or invalid environment variable."""


@dataclass
class Config:
    base_url: str
    username: str
    password: str
    timeout: float
    max_retries: int
    db_path: Path
    periods: list[str]


def month_range(start: str, count: int) -> list[str]:
    """Consecutive monthly periods: month_range('202512', 3) -> ['202512', '202601', '202602']."""
    if len(start) != 6 or not start.isdigit() or not 1 <= int(start[4:]) <= 12:
        raise ValueError(f"start period must be YYYYMM, got {start!r}")
    if count < 1:
        raise ValueError("count must be at least 1")
    year, month = int(start[:4]), int(start[4:])
    periods = []
    for _ in range(count):
        periods.append(f"{year}{month:02d}")
        year, month = (year + 1, 1) if month == 12 else (year, month + 1)
    return periods


def load_config() -> Config:
    load_dotenv(ROOT_DIR / ".env")

    required = ("DHIS2_BASE_URL", "DHIS2_USERNAME", "DHIS2_PASSWORD")
    missing = [name for name in required if not os.getenv(name)]
    if missing:
        raise ConfigError(f"Missing environment variables: {', '.join(missing)} (see .env.example)")

    db_url = os.getenv("DATABASE_URL", "sqlite:///hic.db")
    if not db_url.startswith("sqlite:///"):
        raise ConfigError("DATABASE_URL must be a sqlite:/// URL, e.g. sqlite:///hic.db")
    db_path = Path(db_url.removeprefix("sqlite:///"))
    if not db_path.is_absolute():
        db_path = ROOT_DIR / db_path  # relative paths are relative to the repo root

    try:
        periods = month_range(
            os.getenv("EXTRACT_START_PERIOD", "202512"), env_number("EXTRACT_MONTHS", 12, int)
        )
    except ValueError as exc:
        raise ConfigError(f"Bad EXTRACT_START_PERIOD / EXTRACT_MONTHS: {exc}") from exc

    return Config(
        base_url=os.environ["DHIS2_BASE_URL"].rstrip("/"),
        username=os.environ["DHIS2_USERNAME"],
        password=os.environ["DHIS2_PASSWORD"],
        timeout=env_number("DHIS2_TIMEOUT", 60.0, float),
        max_retries=env_number("DHIS2_MAX_RETRIES", 3, int),
        db_path=db_path,
        periods=periods,
    )


def env_number(name: str, default: N, kind: type[N]) -> N:
    """Read a positive number from the environment, or stop with a clear message."""
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        value = kind(raw)
    except ValueError:
        expected = "a whole number" if kind is int else "a number"
        raise ConfigError(f"{name} must be {expected}, got {raw!r}") from None
    if value <= 0:
        raise ConfigError(f"{name} must be greater than 0, got {raw!r}")
    return value


# --------------------------------------------------------------------------
# DHIS2 API client
# --------------------------------------------------------------------------


class DHIS2Error(Exception):
    """DHIS2 could not give us what we asked for."""


class AuthError(DHIS2Error):
    """Wrong credentials or no permission. Retrying will not help."""


def error_message(response: httpx.Response) -> str:
    """DHIS2 errors are JSON with a 'message' field; otherwise use the start of the body."""
    try:
        body = response.json()
    except ValueError:
        body = None
    if isinstance(body, dict) and body.get("message"):
        return str(body["message"])
    return response.text[:200].strip()


class DHIS2Client:
    """Thin wrapper around httpx that adds retries, paging and analytics parsing."""

    def __init__(self, http: httpx.Client, max_retries: int = 3, backoff: float = 2.0):
        self.http = http
        self.max_retries = max_retries
        self.backoff = backoff  # seconds before the first retry; doubles each time

    def get_json(self, path: str, params=None) -> dict:
        """GET a JSON resource.

        Network errors, timeouts, 429 and 5xx are retried with exponential
        backoff. Auth errors and other 4xx fail at once: the same request
        would fail the same way again.
        """
        last_error = ""
        for attempt in range(1, self.max_retries + 1):
            try:
                response = self.http.get(path, params=params)
            except httpx.TransportError as exc:  # DNS failure, refused connection, timeout...
                last_error = f"cannot reach DHIS2 ({type(exc).__name__}: {exc})"
            else:
                status = response.status_code
                if status in (401, 403):
                    raise AuthError(
                        f"HTTP {status} on {path}: check DHIS2_USERNAME and DHIS2_PASSWORD"
                    )
                if status == 429 or status >= 500:
                    last_error = f"HTTP {status} on {path}"
                elif status >= 400:  # bad request, not found...: the same request fails again
                    raise DHIS2Error(f"HTTP {status} on {path}: {error_message(response)}")
                elif status >= 300:
                    # DHIS2 redirects to its login page when it does not accept the request.
                    raise DHIS2Error(
                        f"HTTP {status} on {path}: check DHIS2_BASE_URL "
                        f"(redirected to {response.headers.get('location', '?')})"
                    )
                else:
                    try:
                        return response.json()
                    except ValueError as exc:
                        raise DHIS2Error(f"{path} did not return JSON") from exc

            if attempt < self.max_retries:
                wait = self.backoff * 2 ** (attempt - 1)
                log.warning(
                    "%s; retry %d of %d in %.0fs", last_error, attempt, self.max_retries - 1, wait
                )
                time.sleep(wait)
        raise DHIS2Error(f"gave up after {self.max_retries} attempts: {last_error}")

    def get_paged(
        self, path: str, collection: str, params: dict | None = None, page_size: int = 50
    ) -> list[dict]:
        """Fetch every page of a DHIS2 metadata collection, e.g. /api/organisationUnits.

        DHIS2 returns {"pager": {"page": 1, "pageCount": 3, ...}, "<collection>": [...]}.
        """
        items: list[dict] = []
        page = 1
        while True:
            body = self.get_json(path, {**(params or {}), "page": page, "pageSize": page_size})
            items.extend(body.get(collection, []))
            pager = body.get("pager") or {}
            page_count = pager.get("pageCount", 1)
            log.debug("%s page %d/%d", path, page, page_count)
            if page >= page_count:
                break
            page += 1

        # Cross-check against the server's own count, so silently dropped items are noticed.
        total = pager.get("total")
        if total is not None and total != len(items):
            log.warning("%s: pager reported %d items but %d were returned", path, total, len(items))
        return items

    def analytics(self, dx: list[str], period: str, ou: str = f"LEVEL-{DISTRICT_LEVEL}") -> dict:
        """One /api/analytics request: the given items, for one period, for every unit in `ou`.

        Aggregate analytics is not paged in DHIS2 2.44 (paging parameters are
        ignored). If a server ever does return metaData.pager, the remaining
        pages are fetched and their rows merged, so no data is lost.
        """
        params = [
            ("dimension", "dx:" + ";".join(dx)),
            ("dimension", f"pe:{period}"),
            ("dimension", f"ou:{ou}"),
        ]
        body = self.get_json("/api/analytics", params)
        pager = (body.get("metaData") or {}).get("pager")
        page = 1
        while pager and page < pager.get("pageCount", 1):
            page += 1
            next_body = self.get_json("/api/analytics", params + [("page", page)])
            body["rows"] = body.get("rows", []) + next_body.get("rows", [])
        return body


Row = tuple[str, str, str, float]  # (dx, period, org_unit, value)


def parse_analytics_rows(body: dict) -> list[Row]:
    """Turn an analytics response into (dx, period, org_unit, value) tuples.

    Columns are found by header name rather than position, and values (which
    DHIS2 sends as strings) are converted to numbers. A period with no data
    comes back with no rows at all, so this returns an empty list.
    """
    rows = body.get("rows") or []
    if not rows:
        return []
    headers = [h["name"] for h in body["headers"]]
    try:
        col = {name: headers.index(name) for name in ("dx", "pe", "ou", "value")}
    except ValueError as exc:
        raise DHIS2Error(f"unexpected analytics headers: {headers}") from exc

    parsed = []
    for row in rows:
        try:
            value = float(row[col["value"]])
        except (TypeError, ValueError):
            log.warning("Skipping non-numeric value in row %s", row)
            continue
        parsed.append((row[col["dx"]], row[col["pe"]], row[col["ou"]], value))
    return parsed


# --------------------------------------------------------------------------
# Database
# --------------------------------------------------------------------------


def now_utc() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def init_db(path: Path | str) -> sqlite3.Connection:
    """Open the database and apply schema.sql (safe to repeat)."""
    conn = sqlite3.connect(path)
    conn.execute("PRAGMA foreign_keys = ON")
    conn.executescript(SCHEMA_FILE.read_text())
    return conn


def write_log(
    conn: sqlite3.Connection,
    run_id: str,
    period: str,
    source: str,
    status: str,
    row_count: int,
    message: str | None = None,
) -> None:
    conn.execute(
        "INSERT INTO extraction_log (run_id, period, source, status, row_count, message, logged_at)"
        " VALUES (?, ?, ?, ?, ?, ?, ?)",
        (run_id, period, source, status, row_count, message, now_utc()),
    )


# --------------------------------------------------------------------------
# Extraction steps
# --------------------------------------------------------------------------


def load_indicators(client: DHIS2Client, conn: sqlite3.Connection) -> list[dict]:
    """Look up each configured data element in DHIS2 and store it in `indicators`."""
    ids = [ind["id"] for ind in INDICATORS]
    elements = client.get_paged(
        "/api/dataElements",
        "dataElements",
        {
            "filter": f"id:in:[{','.join(ids)}]",
            "fields": "id,name,code,dataSetElements[dataSet[id,name,periodType]]",
        },
    )
    by_id = {e["id"]: e for e in elements}

    indicators = []
    for ind in INDICATORS:
        element = by_id.get(ind["id"])
        if element is None:
            raise DHIS2Error(f"data element {ind['id']} ({ind['key']}) not found in DHIS2")
        monthly = [
            s["dataSet"]
            for s in element.get("dataSetElements", [])
            if s["dataSet"].get("periodType") == "Monthly"
        ]
        if not monthly:
            raise DHIS2Error(f"{element['name']} is not reported on any monthly data set")
        dataset = monthly[0]
        indicators.append(
            {
                **ind,
                "code": element.get("code"),
                "name": element["name"],
                "dataset_id": dataset["id"],
                "dataset_name": dataset["name"],
            }
        )

    conn.executemany(
        """INSERT INTO indicators (id, key, code, name, programme_area, dataset_id, dataset_name)
           VALUES (:id, :key, :code, :name, :programme_area, :dataset_id, :dataset_name)
           ON CONFLICT (id) DO UPDATE SET
               key = excluded.key, code = excluded.code, name = excluded.name,
               programme_area = excluded.programme_area,
               dataset_id = excluded.dataset_id, dataset_name = excluded.dataset_name""",
        indicators,
    )
    conn.commit()
    log.info("Indicators: %s", ", ".join(f"{i['key']} = {i['name']}" for i in indicators))
    return indicators


def load_org_units(client: DHIS2Client, conn: sqlite3.Connection) -> int:
    """Store the national unit and its districts. Returns the number of districts.

    The parent is taken from `path` ('/<national id>/<district id>') rather
    than by requesting `parent[id]`: on the DHIS2 2.44 dev build, a paged
    request for `parent[id]` silently leaves out the national unit, because
    it has no parent.
    """
    units = client.get_paged(
        "/api/organisationUnits",
        "organisationUnits",
        {
            "filter": f"level:le:{DISTRICT_LEVEL}",
            "fields": "id,name,level,path",
        },
        page_size=ORG_UNIT_PAGE_SIZE,
    )

    units.sort(key=lambda u: u["level"])  # parents before children (foreign key)
    conn.executemany(
        """INSERT INTO org_units (id, name, level, parent_id) VALUES (?, ?, ?, ?)
           ON CONFLICT (id) DO UPDATE SET
               name = excluded.name, level = excluded.level, parent_id = excluded.parent_id""",
        [(u["id"], u["name"], u["level"], parent_from_path(u.get("path", ""))) for u in units],
    )
    conn.commit()
    districts = sum(1 for u in units if u["level"] == DISTRICT_LEVEL)
    if districts == 0:
        raise DHIS2Error(f"no organisation units found at level {DISTRICT_LEVEL}")
    log.info("Org units: %d fetched (%d districts)", len(units), districts)
    return districts


def parent_from_path(path: str) -> str | None:
    """'/ImspTQPwCqd/O6uvpzGd5pu' -> 'ImspTQPwCqd'; a root unit has no parent."""
    parts = [p for p in path.split("/") if p]
    return parts[-2] if len(parts) >= 2 else None


def keep_districts(rows: list[Row], district_ids: set[str], what: str) -> list[Row]:
    """Drop rows for org units we did not load, with a warning saying which ones."""
    kept = [r for r in rows if r[2] in district_ids]
    if len(kept) < len(rows):
        unknown = sorted({r[2] for r in rows if r[2] not in district_ids})
        log.warning(
            "%s: skipping %d row(s) for unknown org units %s",
            what,
            len(rows) - len(kept),
            ", ".join(unknown),
        )
    return kept


def classify(row_count: int, expected: int) -> str:
    if row_count == 0:
        return "empty"
    return "ok" if row_count >= expected else "partial"


def extract_period(
    client: DHIS2Client,
    conn: sqlite3.Connection,
    period: str,
    indicators: list[dict],
    run_id: str,
    raw_dir: Path | None = None,
) -> None:
    """Fetch and store one month: indicator values, then reporting rates."""
    district_ids = {
        r[0] for r in conn.execute("SELECT id FROM org_units WHERE level = ?", (DISTRICT_LEVEL,))
    }
    expected = len(district_ids)
    extracted_at = now_utc()

    # 1. Indicator values: one request for all indicators in this month.
    body = client.analytics([i["id"] for i in indicators], period)
    save_raw(raw_dir, f"values_{period}.json", body)
    rows = keep_districts(parse_analytics_rows(body), district_ids, f"{period} values")
    conn.executemany(
        """INSERT INTO data_values (indicator_id, org_unit_id, period, value, extracted_at)
           VALUES (?, ?, ?, ?, ?)
           ON CONFLICT (indicator_id, org_unit_id, period)
           DO UPDATE SET value = excluded.value, extracted_at = excluded.extracted_at""",
        [(dx, ou, pe, value, extracted_at) for dx, pe, ou, value in rows],
    )
    for ind in indicators:
        n = sum(1 for r in rows if r[0] == ind["id"])
        status = classify(n, expected)
        message = None
        if status != "ok":
            message = f"{n} of {expected} districts reported"
            log.warning("%s %s: %s (%s)", period, ind["key"], status.upper(), message)
        write_log(conn, run_id, period, f"values:{ind['key']}", status, n, message)

    # 2. Reporting rates of the data sets those indicators are reported on.
    datasets = {i["dataset_id"]: i["dataset_name"] for i in indicators}
    body = client.analytics([f"{ds}.REPORTING_RATE" for ds in datasets], period)
    save_raw(raw_dir, f"rates_{period}.json", body)
    rate_rows = keep_districts(parse_analytics_rows(body), district_ids, f"{period} rates")
    rates = [(dx.split(".")[0], ou, pe, value, extracted_at) for dx, pe, ou, value in rate_rows]
    conn.executemany(
        """INSERT INTO reporting_rates (dataset_id, org_unit_id, period, rate, extracted_at)
           VALUES (?, ?, ?, ?, ?)
           ON CONFLICT (dataset_id, org_unit_id, period)
           DO UPDATE SET rate = excluded.rate, extracted_at = excluded.extracted_at""",
        rates,
    )
    for ds_id, ds_name in datasets.items():
        n = sum(1 for r in rates if r[0] == ds_id)
        write_log(conn, run_id, period, f"rate:{ds_name}", classify(n, expected), n)

    conn.commit()
    log.info("%s: %d values, %d reporting rates", period, len(rows), len(rates))


def save_raw(raw_dir: Path | None, filename: str, body: dict) -> None:
    """Keep the untouched API response, since the demo server is reset from time to time.

    Keys are sorted because DHIS2 returns them in no fixed order; this way a
    re-run with the same data leaves the files unchanged.
    """
    if raw_dir is None:
        return
    raw_dir.mkdir(parents=True, exist_ok=True)
    (raw_dir / filename).write_text(json.dumps(body, indent=1, sort_keys=True) + "\n")


def export_sample_csv(conn: sqlite3.Connection, path: Path) -> int:
    """Write every extracted value, with readable names, to a CSV for reviewers."""
    rows = conn.execute(
        """SELECT d.period, o.name, i.key, i.name, d.value
           FROM data_values d
           JOIN org_units o ON o.id = d.org_unit_id
           JOIN indicators i ON i.id = d.indicator_id
           ORDER BY i.key, d.period, o.name"""
    ).fetchall()
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["period", "district", "indicator_key", "indicator_name", "value"])
        for period, district, key, name, value in rows:
            writer.writerow(
                [period, district, key, name, int(value) if value.is_integer() else value]
            )
    return len(rows)


def print_summary(conn: sqlite3.Connection, run_id: str) -> None:
    print("\nRows in database per indicator:")
    for key, n, first, last in conn.execute(
        """SELECT i.key, COUNT(d.value), MIN(d.period), MAX(d.period)
           FROM indicators i LEFT JOIN data_values d ON d.indicator_id = i.id
           GROUP BY i.key ORDER BY i.key"""
    ):
        print(f"  {key:<8} {n:>4} rows  ({first} to {last})")
    gaps = conn.execute(
        """SELECT period, source, status, row_count FROM extraction_log
           WHERE run_id = ? AND status != 'ok' ORDER BY period, source""",
        (run_id,),
    ).fetchall()
    if gaps:
        print("\nMonths that were not complete in this run:")
        for period, source, status, n in gaps:
            print(f"  {period}  {source:<28} {status:<8} {n} rows")


# --------------------------------------------------------------------------
# Entry point
# --------------------------------------------------------------------------


def main() -> int:
    logging.basicConfig(
        level=logging.INFO, datefmt="%H:%M:%S", format="%(asctime)s %(levelname)-7s %(message)s"
    )
    logging.getLogger("httpx").setLevel(logging.WARNING)  # hide per-request logs

    try:
        cfg = load_config()
    except ConfigError as exc:
        log.error("Configuration error: %s", exc)
        return 2
    run_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    log.info(
        "Run %s: %s, %s to %s, into %s",
        run_id,
        cfg.base_url,
        cfg.periods[0],
        cfg.periods[-1],
        cfg.db_path.name,
    )

    conn = init_db(cfg.db_path)
    http = httpx.Client(
        base_url=cfg.base_url,
        auth=(cfg.username, cfg.password),
        timeout=cfg.timeout,
        headers={"Accept": "application/json"},
    )
    client = DHIS2Client(http, max_retries=cfg.max_retries)
    failed: list[str] = []
    try:
        try:
            indicators = load_indicators(client, conn)
            load_org_units(client, conn)
        except DHIS2Error as exc:
            log.error("Cannot start the extraction: %s", exc)
            return 2

        for period in cfg.periods:
            try:
                extract_period(client, conn, period, indicators, run_id, RAW_DIR)
            except AuthError as exc:  # every later month would fail the same way
                log.error("Stopping: %s", exc)
                return 2
            except DHIS2Error as exc:  # keep going; a re-run fills the gap
                conn.rollback()
                log.error("%s failed: %s", period, exc)
                write_log(conn, run_id, period, "all", "failed", 0, str(exc))
                conn.commit()
                failed.append(period)

        n = export_sample_csv(conn, SAMPLE_CSV)
        log.info("Wrote %d rows to %s", n, SAMPLE_CSV.relative_to(ROOT_DIR))
        print_summary(conn, run_id)
    finally:
        http.close()
        conn.close()

    if failed:
        log.error(
            "%d month(s) failed: %s. Run again to fill them in.", len(failed), ", ".join(failed)
        )
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
