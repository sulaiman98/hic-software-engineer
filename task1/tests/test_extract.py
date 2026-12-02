"""Offline tests for the extractor.

DHIS2 is replaced by httpx.MockTransport: each test supplies a small function
that plays the server, so no network or credentials are needed.
"""

import httpx
import pytest

import extract
from extract import AuthError, DHIS2Client, DHIS2Error


def make_client(handler, max_retries=3):
    http = httpx.Client(transport=httpx.MockTransport(handler), base_url="https://dhis2.test")
    return DHIS2Client(http, max_retries=max_retries, backoff=0)  # backoff=0: no real waiting


def analytics_body(rows):
    return {
        "headers": [{"name": "dx"}, {"name": "pe"}, {"name": "ou"}, {"name": "value"}],
        "metaData": {"items": {}, "dimensions": {}},
        "rows": rows,
    }


# ---------------------------------------------------------------- periods


def test_month_range_crosses_year_end():
    assert extract.month_range("202511", 3) == ["202511", "202512", "202601"]


@pytest.mark.parametrize("bad", ["2025-01", "202513", "abc", "20251"])
def test_month_range_rejects_bad_period(bad):
    with pytest.raises(ValueError):
        extract.month_range(bad, 12)


# ---------------------------------------------------------------- errors and retries


def test_retries_server_errors_then_succeeds():
    calls = []

    def handler(request):
        calls.append(request)
        if len(calls) < 3:
            return httpx.Response(503)
        return httpx.Response(200, json={"ok": True})

    assert make_client(handler).get_json("/api/system/info") == {"ok": True}
    assert len(calls) == 3


def test_gives_up_when_server_unreachable():
    calls = []

    def handler(request):
        calls.append(request)
        raise httpx.ConnectError("connection refused")

    with pytest.raises(DHIS2Error, match="gave up after 3 attempts"):
        make_client(handler).get_json("/api/system/info")
    assert len(calls) == 3


def test_auth_error_is_not_retried():
    calls = []

    def handler(request):
        calls.append(request)
        return httpx.Response(401)

    with pytest.raises(AuthError):
        make_client(handler).get_json("/api/system/info")
    assert len(calls) == 1


def test_client_error_is_not_retried():
    calls = []

    def handler(request):
        calls.append(request)
        return httpx.Response(404, text="Not Found")

    with pytest.raises(DHIS2Error, match="HTTP 404"):
        make_client(handler).get_json("/api/nothing")
    assert len(calls) == 1


def test_dhis2_json_error_message_is_reported_cleanly():
    # What the demo server returns while its analytics tables are being rebuilt.
    def handler(request):
        return httpx.Response(
            409,
            json={
                "httpStatusCode": 409,
                "message": "Please ensure analytics job was run",
                "devMessage": "long SQL error...",
            },
        )

    with pytest.raises(DHIS2Error) as err:
        make_client(handler).get_json("/api/analytics")
    assert str(err.value) == "HTTP 409 on /api/analytics: Please ensure analytics job was run"


def test_redirect_to_login_page_is_reported():
    def handler(request):
        return httpx.Response(302, headers={"location": "https://dhis2.test/login/"})

    with pytest.raises(DHIS2Error, match="DHIS2_BASE_URL"):
        make_client(handler).get_json("/api/organisationUnits")


# ---------------------------------------------------------------- pagination


def test_get_paged_fetches_every_page():
    pages = {1: ["Bo", "Bombali"], 2: ["Bonthe", "Kailahun"], 3: ["Kambia"]}

    def handler(request):
        page = int(request.url.params["page"])
        return httpx.Response(
            200,
            json={
                "pager": {"page": page, "pageCount": 3, "total": 5},
                "organisationUnits": [{"name": n} for n in pages[page]],
            },
        )

    units = make_client(handler).get_paged(
        "/api/organisationUnits", "organisationUnits", page_size=2
    )
    assert [u["name"] for u in units] == ["Bo", "Bombali", "Bonthe", "Kailahun", "Kambia"]


def test_get_paged_warns_when_items_go_missing(caplog):
    def handler(request):
        return httpx.Response(
            200,
            json={
                "pager": {"page": 1, "pageCount": 1, "total": 14},
                "organisationUnits": [{"name": "Bo"}],
            },
        )

    make_client(handler).get_paged("/api/organisationUnits", "organisationUnits")
    assert "pager reported 14 items but 1 were returned" in caplog.text


@pytest.mark.parametrize(
    "path, parent",
    [
        ("/ImspTQPwCqd/O6uvpzGd5pu", "ImspTQPwCqd"),
        ("/ImspTQPwCqd", None),
        ("", None),
    ],
)
def test_parent_from_path(path, parent):
    assert extract.parent_from_path(path) == parent


def test_analytics_merges_pages_if_server_pages():
    def handler(request):
        page = int(request.url.params.get("page", 1))
        body = analytics_body([["dx1", "202601", f"ou{page}", "1"]])
        body["metaData"]["pager"] = {"page": page, "pageCount": 2}
        return httpx.Response(200, json=body)

    body = make_client(handler).analytics(["dx1"], "202601")
    assert [r[2] for r in body["rows"]] == ["ou1", "ou2"]


def test_parse_analytics_rows_uses_header_names_and_skips_bad_values():
    body = {
        "headers": [{"name": "value"}, {"name": "ou"}, {"name": "pe"}, {"name": "dx"}],
        "rows": [["12", "ouA", "202601", "dxA"], ["n/a", "ouB", "202601", "dxA"]],
    }
    assert extract.parse_analytics_rows(body) == [("dxA", "202601", "ouA", 12.0)]


def test_parse_analytics_rows_empty_period():
    assert extract.parse_analytics_rows(analytics_body([])) == []


# ---------------------------------------------------------------- loading a month

INDICATORS = [
    {"id": "IND_A", "key": "a", "dataset_id": "DS_1", "dataset_name": "Form 1"},
    {"id": "IND_B", "key": "b", "dataset_id": "DS_1", "dataset_name": "Form 1"},
]


@pytest.fixture
def db():
    conn = extract.init_db(":memory:")
    conn.executemany(
        "INSERT INTO org_units VALUES (?, ?, ?, ?)",
        [
            ("NAT", "Country", 1, None),
            ("D1", "District 1", 2, "NAT"),
            ("D2", "District 2", 2, "NAT"),
        ],
    )
    conn.executemany(
        "INSERT INTO indicators VALUES (?, ?, NULL, ?, 'Area', 'DS_1', 'Form 1')",
        [("IND_A", "a", "Indicator A"), ("IND_B", "b", "Indicator B")],
    )
    yield conn
    conn.close()


def fake_dhis2(value_rows):
    """A server where indicator A has data, indicator B has none, and rates exist."""

    def handler(request):
        dx = request.url.params.get_list("dimension")[0]
        if "REPORTING_RATE" in dx:
            return httpx.Response(
                200,
                json=analytics_body(
                    [
                        ["DS_1.REPORTING_RATE", "202601", "D1", "90.5"],
                        ["DS_1.REPORTING_RATE", "202601", "D2", "70"],
                    ]
                ),
            )
        return httpx.Response(200, json=analytics_body(value_rows))

    return handler


def test_extract_period_stores_values_and_logs_empty_indicator(db):
    rows = [["IND_A", "202601", "D1", "10"], ["IND_A", "202601", "D2", "20"]]
    extract.extract_period(make_client(fake_dhis2(rows)), db, "202601", INDICATORS, "run1")

    values = db.execute(
        "SELECT indicator_id, org_unit_id, value FROM data_values ORDER BY 2"
    ).fetchall()
    assert values == [("IND_A", "D1", 10.0), ("IND_A", "D2", 20.0)]

    log = dict(db.execute("SELECT source, status FROM extraction_log").fetchall())
    assert log == {"values:a": "ok", "values:b": "empty", "rate:Form 1": "ok"}

    rates = db.execute("SELECT org_unit_id, rate FROM reporting_rates ORDER BY 1").fetchall()
    assert rates == [("D1", 90.5), ("D2", 70.0)]


def test_extract_period_marks_partial_month(db):
    rows = [["IND_A", "202601", "D1", "10"]]  # D2 did not report
    extract.extract_period(make_client(fake_dhis2(rows)), db, "202601", INDICATORS, "run1")
    status = db.execute("SELECT status FROM extraction_log WHERE source = 'values:a'").fetchone()[0]
    assert status == "partial"


def test_rerun_updates_instead_of_duplicating(db):
    extract.extract_period(
        make_client(fake_dhis2([["IND_A", "202601", "D1", "10"]])), db, "202601", INDICATORS, "run1"
    )
    extract.extract_period(
        make_client(fake_dhis2([["IND_A", "202601", "D1", "15"]])), db, "202601", INDICATORS, "run2"
    )
    assert db.execute("SELECT COUNT(*), MAX(value) FROM data_values").fetchone() == (1, 15.0)


def test_rows_for_unknown_org_units_are_skipped_with_warning(db, caplog):
    rows = [["IND_A", "202601", "D1", "10"], ["IND_A", "202601", "SOMEWHERE_ELSE", "99"]]
    extract.extract_period(make_client(fake_dhis2(rows)), db, "202601", INDICATORS, "run1")
    assert db.execute("SELECT COUNT(*) FROM data_values").fetchone()[0] == 1
    assert "skipping 1 row(s) for unknown org units SOMEWHERE_ELSE" in caplog.text


# ---------------------------------------------------------------- org units


def test_load_org_units_pages_and_links_districts_to_national():
    # National unit deliberately last, on page 2: it must still be inserted
    # before the districts that point to it (foreign key).
    units = [
        {"id": "D1", "name": "District 1", "level": 2, "path": "/NAT/D1"},
        {"id": "D2", "name": "District 2", "level": 2, "path": "/NAT/D2"},
        {"id": "NAT", "name": "Country", "level": 1, "path": "/NAT"},
    ]

    def handler(request):
        page = int(request.url.params["page"])
        return httpx.Response(
            200,
            json={
                "pager": {"page": page, "pageCount": 2, "total": 3},
                "organisationUnits": units[:2] if page == 1 else units[2:],
            },
        )

    conn = extract.init_db(":memory:")
    assert extract.load_org_units(make_client(handler), conn) == 2
    stored = conn.execute("SELECT id, level, parent_id FROM org_units ORDER BY id").fetchall()
    assert stored == [("D1", 2, "NAT"), ("D2", 2, "NAT"), ("NAT", 1, None)]


def test_load_org_units_fails_when_no_districts():
    def handler(request):
        return httpx.Response(200, json={"pager": {"pageCount": 1}, "organisationUnits": []})

    with pytest.raises(DHIS2Error, match="no organisation units"):
        extract.load_org_units(make_client(handler), extract.init_db(":memory:"))


# ---------------------------------------------------------------- configuration


def test_env_number_uses_default_when_unset(monkeypatch):
    monkeypatch.delenv("DHIS2_TIMEOUT", raising=False)
    assert extract.env_number("DHIS2_TIMEOUT", 60.0, float) == 60.0


@pytest.mark.parametrize(
    "raw, message", [("abc", "must be a whole number"), ("0", "greater than 0")]
)
def test_env_number_rejects_bad_values(monkeypatch, raw, message):
    monkeypatch.setenv("DHIS2_MAX_RETRIES", raw)
    with pytest.raises(extract.ConfigError, match=message):
        extract.env_number("DHIS2_MAX_RETRIES", 3, int)
