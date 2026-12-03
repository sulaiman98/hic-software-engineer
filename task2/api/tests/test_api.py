"""Endpoint tests: the happy path and the error cases for each route."""

import sqlite3

import pytest

from .conftest import use_database

# ---------------------------------------------------------------- GET /indicators


def test_indicators_lists_every_indicator(client):
    response = client.get("/indicators")
    assert response.status_code == 200
    assert response.json() == [
        {"key": "malaria", "name": "Malaria positive", "code": "DE_1", "programme_area": "Malaria"},
        {
            "key": "anc1",
            "name": "ANC 1st visit",
            "code": "DE_2",
            "programme_area": "Maternal health",
        },
    ]


def test_indicators_empty_database_returns_empty_list(client, db_path):
    with sqlite3.connect(db_path) as conn:
        conn.execute("DELETE FROM data_values")
        conn.execute("DELETE FROM indicators")
    response = client.get("/indicators")
    assert response.status_code == 200
    assert response.json() == []


# ---------------------------------------------------------------- GET /data


def test_data_district_level(client):
    response = client.get("/data", params={"indicator": "anc1", "period": "202601"})
    assert response.status_code == 200
    body = response.json()
    assert body["level"] == "district"
    assert [(v["org_unit"], v["value"]) for v in body["values"]] == [("Alpha", 5), ("Bravo", 7.5)]
    assert body["districts_reported"] == 2
    assert body["districts_expected"] == 3
    assert body["missing_districts"] == ["Charlie"]


def test_data_national_level_sums_districts_and_shows_coverage(client):
    response = client.get(
        "/data", params={"indicator": "anc1", "period": "202601", "level": "national"}
    )
    assert response.status_code == 200
    body = response.json()
    assert body["values"] == [{"org_unit": "Testland", "org_unit_id": "NAT", "value": 12.5}]
    assert (body["districts_reported"], body["districts_expected"]) == (2, 3)


@pytest.mark.parametrize("name", ["malaria", "MALARIA", "Malaria positive", "DE_1", "IND_M"])
def test_data_accepts_key_name_code_or_uid(client, name):
    response = client.get("/data", params={"indicator": name, "period": "202601"})
    assert response.status_code == 200
    assert response.json()["indicator"] == "malaria"


def test_data_unknown_indicator_is_404_and_lists_valid_keys(client):
    response = client.get("/data", params={"indicator": "dengue", "period": "202601"})
    assert response.status_code == 404
    assert "malaria" in response.json()["detail"]


@pytest.mark.parametrize("period", ["2026-01", "202613", "202600", "abc", "20261"])
def test_data_badly_formed_period_is_422(client, period):
    response = client.get("/data", params={"indicator": "malaria", "period": period})
    assert response.status_code == 422


def test_data_unknown_level_is_422(client):
    response = client.get("/data", params={"indicator": "malaria", "level": "province"})
    assert response.status_code == 422


def test_data_missing_indicator_is_422(client):
    assert client.get("/data", params={"period": "202601"}).status_code == 422


def test_data_month_never_extracted_is_404(client):
    response = client.get("/data", params={"indicator": "malaria", "period": "202512"})
    assert response.status_code == 404
    assert "202601 to 202603" in response.json()["detail"]


def test_data_extracted_month_without_data_is_empty_200(client):
    for level in ("district", "national"):
        response = client.get(
            "/data", params={"indicator": "malaria", "period": "202603", "level": level}
        )
        assert response.status_code == 200
        assert response.json()["values"] == []
        assert response.json()["districts_reported"] == 0


@pytest.mark.parametrize("indicator, latest", [("malaria", "202602"), ("anc1", "202601")])
def test_data_defaults_to_latest_month_with_data_for_that_indicator(client, indicator, latest):
    response = client.get("/data", params={"indicator": indicator})
    assert response.status_code == 200
    assert response.json()["period"] == latest


# ---------------------------------------------------------------- GET /completeness


def test_completeness_per_district(client):
    response = client.get("/completeness", params={"period": "202601"})
    assert response.status_code == 200
    body = response.json()
    assert body["expected_per_district"] == 2
    assert body["overall_completeness_pct"] == 83.3  # 5 of 6
    by_name = {d["district"]: d for d in body["districts"]}
    assert by_name["Alpha"]["completeness_pct"] == 100.0
    assert by_name["Alpha"]["reporting_rates"] == {"Morbidity": 100.0, "Reproductive": 95.5}
    assert by_name["Charlie"]["completeness_pct"] == 50.0
    assert by_name["Charlie"]["missing"] == ["anc1"]
    assert by_name["Charlie"]["reporting_rates"] == {}


def test_completeness_lists_districts_that_reported_nothing(client):
    body = client.get("/completeness", params={"period": "202603"}).json()
    assert [d["completeness_pct"] for d in body["districts"]] == [0.0, 0.0, 0.0]
    assert body["districts"][0]["missing"] == ["anc1", "malaria"]


def test_completeness_defaults_to_latest_month_with_data(client):
    assert client.get("/completeness").json()["period"] == "202602"


def test_completeness_month_never_extracted_is_404(client):
    assert client.get("/completeness", params={"period": "203001"}).status_code == 404


def test_completeness_badly_formed_period_is_422(client):
    assert client.get("/completeness", params={"period": "Jan 2026"}).status_code == 422


# ---------------------------------------------------------------- POST /flag

FLAG = {"district": "alpha", "indicator": "malaria", "period": "202602", "reason": "Value too low"}


def test_flag_is_stored_and_returned_with_201(client, db_path):
    response = client.post("/flag", json=FLAG)
    assert response.status_code == 201
    body = response.json()
    assert body["id"] == 1
    assert (body["district"], body["indicator"], body["period"]) == ("Alpha", "malaria", "202602")
    assert body["created_at"]

    with sqlite3.connect(db_path) as conn:
        stored = conn.execute("SELECT org_unit_id, indicator_id, period, reason FROM flags")
        assert stored.fetchall() == [("D_A", "IND_M", "202602", "Value too low")]


@pytest.mark.parametrize("field, value", [("district", "Atlantis"), ("indicator", "dengue")])
def test_flag_unknown_district_or_indicator_is_404(client, field, value):
    response = client.post("/flag", json={**FLAG, field: value})
    assert response.status_code == 404
    assert value in response.json()["detail"]


@pytest.mark.parametrize(
    "change",
    [
        {"reason": "  "},  # blank after trimming
        {"reason": "x" * 501},
        {"period": "2026-02"},
        {"district": ""},
    ],
)
def test_flag_badly_formed_body_is_422(client, change):
    assert client.post("/flag", json={**FLAG, **change}).status_code == 422


def test_flag_missing_field_is_422(client):
    body = {k: v for k, v in FLAG.items() if k != "reason"}
    assert client.post("/flag", json=body).status_code == 422


# ---------------------------------------------------------------- no database


def test_missing_database_is_503_and_no_file_is_created(client, tmp_path):
    missing = tmp_path / "nowhere.db"
    use_database(missing)
    response = client.get("/indicators")
    assert response.status_code == 503
    assert "task1/extract.py" in response.json()["detail"]
    assert not missing.exists()


# ---------------------------------------------------------------- Task 3 page


def test_dashboard_page_is_served_without_hiding_the_api(client):
    page = client.get("/")
    assert page.status_code == 200
    assert "text/html" in page.headers["content-type"]
    assert "HIC District Dashboard" in page.text
    assert client.get("/app.js").status_code == 200
    assert client.get("/indicators").headers["content-type"] == "application/json"
