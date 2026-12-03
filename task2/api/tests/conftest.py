"""Test fixtures: a small temporary database built from Task 1's real schema.

The app's database dependency is swapped for this one, so the tests never
touch hic.db and need no network.

Fixture data (two indicators, three districts):
    202601  malaria: Alpha 10, Bravo 20, Charlie 30   anc1: Alpha 5, Bravo 7.5
    202602  malaria: Alpha 12                         anc1: nothing
    202603  extracted, but nothing reported
"""

import sqlite3
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from task2.api import db
from task2.api.main import app

SCHEMA = db.ROOT_DIR / "task1" / "schema.sql"
NOW = "2026-01-01T00:00:00+00:00"


@pytest.fixture
def db_path(tmp_path: Path) -> Path:
    path = tmp_path / "test.db"
    conn = sqlite3.connect(path)
    conn.executescript(SCHEMA.read_text())
    conn.executemany(
        "INSERT INTO org_units VALUES (?, ?, ?, ?)",
        [
            ("NAT", "Testland", 1, None),
            ("D_A", "Alpha", 2, "NAT"),
            ("D_B", "Bravo", 2, "NAT"),
            ("D_C", "Charlie", 2, "NAT"),
        ],
    )
    conn.executemany(
        "INSERT INTO indicators VALUES (?, ?, ?, ?, ?, ?, ?)",
        [
            ("IND_M", "malaria", "DE_1", "Malaria positive", "Malaria", "DS_M", "Morbidity"),
            ("IND_A", "anc1", "DE_2", "ANC 1st visit", "Maternal health", "DS_R", "Reproductive"),
        ],
    )
    conn.executemany(
        "INSERT INTO data_values VALUES (?, ?, ?, ?, ?)",
        [
            ("IND_M", "D_A", "202601", 10, NOW),
            ("IND_M", "D_B", "202601", 20, NOW),
            ("IND_M", "D_C", "202601", 30, NOW),
            ("IND_A", "D_A", "202601", 5, NOW),
            ("IND_A", "D_B", "202601", 7.5, NOW),
            ("IND_M", "D_A", "202602", 12, NOW),
        ],
    )
    conn.executemany(
        "INSERT INTO reporting_rates VALUES (?, ?, ?, ?, ?)",
        [("DS_M", "D_A", "202601", 100, NOW), ("DS_R", "D_A", "202601", 95.5, NOW)],
    )
    conn.executemany(
        "INSERT INTO extraction_log (run_id, period, source, status, row_count, logged_at)"
        " VALUES ('run1', ?, 'values:malaria', ?, 0, ?)",
        [("202601", "ok", NOW), ("202602", "partial", NOW), ("202603", "empty", NOW)],
    )
    conn.commit()
    conn.close()
    return path


def use_database(path: Path) -> None:
    def override() -> Iterator[sqlite3.Connection]:
        yield from db.session(path)

    app.dependency_overrides[db.get_db] = override


@pytest.fixture
def client(db_path: Path) -> Iterator[TestClient]:
    use_database(db_path)
    yield TestClient(app)
    app.dependency_overrides.clear()
