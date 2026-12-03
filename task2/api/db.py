"""Database access for the API: the connection dependency and every SQL query.

The API only reads the SQLite database built by task1/extract.py (plus writes
flags). The tables in task1/schema.sql are the contract between the two tasks.
"""

import os
import sqlite3
from collections.abc import Iterator
from datetime import datetime, timezone
from pathlib import Path

from dotenv import load_dotenv
from fastapi import HTTPException, status

ROOT_DIR = Path(__file__).resolve().parents[2]
DISTRICT_LEVEL = 2
NATIONAL_LEVEL = 1


def database_path() -> Path:
    """Read DATABASE_URL (same variable as Task 1), resolving relative paths from the repo root."""
    load_dotenv(ROOT_DIR / ".env")
    url = os.getenv("DATABASE_URL", "sqlite:///hic.db")
    prefix = "sqlite:///"
    if not url.startswith(prefix):
        raise RuntimeError(f"DATABASE_URL must start with {prefix!r}, got {url!r}")
    path = Path(url[len(prefix) :])
    return path if path.is_absolute() else ROOT_DIR / path


def session(path: Path) -> Iterator[sqlite3.Connection]:
    """Yield one connection for one request and always close it.

    mode=rw refuses to create the file, so a missing database gives a clear 503
    instead of SQLite silently creating an empty one.
    """
    try:
        # check_same_thread=False: FastAPI may open the connection in one worker
        # thread and use it in another. It is never shared between requests.
        conn = sqlite3.connect(f"file:{path}?mode=rw", uri=True, check_same_thread=False)
    except sqlite3.OperationalError as exc:
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            f"Database not found at {path}. Run `python task1/extract.py` first.",
        ) from exc
    conn.row_factory = sqlite3.Row  # rows behave like dicts: row["name"]
    conn.execute("PRAGMA foreign_keys = ON")
    try:
        yield conn
    finally:
        conn.close()


def get_db() -> Iterator[sqlite3.Connection]:
    """FastAPI dependency. Tests replace it with a temporary database."""
    yield from session(database_path())


# ---------------------------------------------------------------- indicators


def list_indicators(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT id, key, name, code, programme_area FROM indicators ORDER BY programme_area"
    ).fetchall()


def find_indicator(conn: sqlite3.Connection, text: str) -> sqlite3.Row | None:
    """Match the API key ('malaria'), DHIS2 name, code or UID, ignoring case."""
    return conn.execute(
        """
        SELECT id, key, name FROM indicators
        WHERE lower(key) = lower(:t) OR lower(name) = lower(:t)
           OR lower(code) = lower(:t) OR id = :t
        """,
        {"t": text.strip()},
    ).fetchone()


# ---------------------------------------------------------------- org units


def find_district(conn: sqlite3.Connection, text: str) -> sqlite3.Row | None:
    """Match a district by name ('Bo', ignoring case) or DHIS2 UID."""
    return conn.execute(
        "SELECT id, name FROM org_units WHERE level = ? AND (lower(name) = lower(?) OR id = ?)",
        (DISTRICT_LEVEL, text.strip(), text.strip()),
    ).fetchone()


def list_districts(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT id, name FROM org_units WHERE level = ? ORDER BY name", (DISTRICT_LEVEL,)
    ).fetchall()


def national_unit(conn: sqlite3.Connection) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT id, name FROM org_units WHERE level = ? LIMIT 1", (NATIONAL_LEVEL,)
    ).fetchone()


# ---------------------------------------------------------------- periods


def extracted_periods(conn: sqlite3.Connection) -> list[str]:
    """Months the extractor fetched successfully, whether or not they held data."""
    rows = conn.execute(
        """
        SELECT period FROM extraction_log WHERE status != 'failed'
        UNION
        SELECT period FROM data_values
        ORDER BY period
        """
    ).fetchall()
    return [r["period"] for r in rows]


def latest_period_with_data(
    conn: sqlite3.Connection, indicator_id: str | None = None
) -> str | None:
    """Most recent month with at least one value (for one indicator, or any)."""
    row = conn.execute(
        "SELECT MAX(period) AS period FROM data_values WHERE :ind IS NULL OR indicator_id = :ind",
        {"ind": indicator_id},
    ).fetchone()
    return row["period"]


# ---------------------------------------------------------------- data values


def district_values(conn: sqlite3.Connection, indicator_id: str, period: str) -> list[sqlite3.Row]:
    """One row per district that reported this indicator in this month."""
    return conn.execute(
        """
        SELECT o.id, o.name, d.value
        FROM data_values d
        JOIN org_units o ON o.id = d.org_unit_id
        WHERE d.indicator_id = ? AND d.period = ? AND o.level = ?
        ORDER BY o.name
        """,
        (indicator_id, period, DISTRICT_LEVEL),
    ).fetchall()


# ---------------------------------------------------------------- completeness


def completeness(conn: sqlite3.Connection, period: str) -> list[sqlite3.Row]:
    """Per district: how many of the indicators have a value this month.

    CROSS JOIN builds every district x indicator pair; the LEFT JOIN keeps
    pairs with no value, so a district that reported nothing still appears.
    """
    return conn.execute(
        """
        SELECT o.id, o.name,
               COUNT(d.value) AS reported,
               COUNT(*) AS expected,
               GROUP_CONCAT(CASE WHEN d.value IS NULL THEN i.key END) AS missing
        FROM org_units o
        CROSS JOIN indicators i
        LEFT JOIN data_values d
               ON d.org_unit_id = o.id AND d.indicator_id = i.id AND d.period = ?
        WHERE o.level = ?
        GROUP BY o.id
        ORDER BY o.name
        """,
        (period, DISTRICT_LEVEL),
    ).fetchall()


def reporting_rates(conn: sqlite3.Connection, period: str) -> list[sqlite3.Row]:
    """DHIS2 reporting rate of each indicator's data set, per district."""
    return conn.execute(
        """
        SELECT r.org_unit_id, ds.dataset_name, r.rate
        FROM reporting_rates r
        JOIN (SELECT DISTINCT dataset_id, dataset_name FROM indicators) ds
          ON ds.dataset_id = r.dataset_id
        WHERE r.period = ?
        ORDER BY ds.dataset_name
        """,
        (period,),
    ).fetchall()


# ---------------------------------------------------------------- flags


def insert_flag(
    conn: sqlite3.Connection, org_unit_id: str, indicator_id: str, period: str, reason: str
) -> sqlite3.Row:
    created_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
    cursor = conn.execute(
        """
        INSERT INTO flags (org_unit_id, indicator_id, period, reason, created_at)
        VALUES (?, ?, ?, ?, ?)
        """,
        (org_unit_id, indicator_id, period, reason, created_at),
    )
    conn.commit()
    return conn.execute(
        "SELECT id, period, reason, created_at FROM flags WHERE id = ?", (cursor.lastrowid,)
    ).fetchone()
