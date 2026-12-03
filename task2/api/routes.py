"""The API endpoints: turn each request into a query and the result into JSON.

Status codes: 200 read, 201 created, 422 badly formed input (FastAPI checks it),
404 well-formed input that names something we do not have, 503 no database.
A month that was extracted but has no data is a 200 with an empty list.
"""

import sqlite3
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, status

from . import db
from .schemas import (
    PERIOD_PATTERN,
    CompletenessResponse,
    DataResponse,
    DataValue,
    DistrictCompleteness,
    FlagIn,
    FlagOut,
    Indicator,
    Level,
    Number,
)

router = APIRouter()

Conn = Annotated[sqlite3.Connection, Depends(db.get_db)]
OptionalPeriod = Annotated[
    str | None,
    Query(
        pattern=PERIOD_PATTERN,
        description="Month as YYYYMM. Defaults to the most recent month with data.",
        examples=["202611"],
    ),
]


def not_found(message: str) -> HTTPException:
    return HTTPException(status.HTTP_404_NOT_FOUND, message)


def number(value: float) -> Number:
    """147.0 -> 147: the indicators are counts, so show them as whole numbers."""
    return int(value) if value.is_integer() else value


def lookup_indicator(conn: sqlite3.Connection, text: str) -> sqlite3.Row:
    indicator = db.find_indicator(conn, text)
    if indicator is None:
        keys = ", ".join(row["key"] for row in db.list_indicators(conn))
        raise not_found(f"Unknown indicator '{text}'. Valid keys: {keys}")
    return indicator


def resolve_period(
    conn: sqlite3.Connection, requested: str | None, indicator_id: str | None = None
) -> str:
    """Check a requested month was extracted, or pick the latest month with data."""
    if requested is None:
        latest = db.latest_period_with_data(conn, indicator_id)
        if latest is None:
            raise not_found("No data has been extracted yet. Run `python task1/extract.py`.")
        return latest
    periods = db.extracted_periods(conn)
    if requested not in periods:
        available = f"{periods[0]} to {periods[-1]}" if periods else "none"
        raise not_found(f"Period {requested} has not been extracted. Available: {available}")
    return requested


@router.get("/indicators", response_model=list[Indicator])
def get_indicators(conn: Conn) -> list[Indicator]:
    """The indicators in the database, with their programme area."""
    return [Indicator(**dict(row)) for row in db.list_indicators(conn)]


@router.get("/data", response_model=DataResponse)
def get_data(
    conn: Conn,
    indicator: Annotated[
        str, Query(min_length=1, description="Key, name, code or UID", examples=["malaria"])
    ],
    period: OptionalPeriod = None,
    level: Level = Level.district,
) -> DataResponse:
    """Values for one indicator and month, per district or as a national total.

    The national total is the sum of the districts that reported, so
    `districts_reported` and `missing_districts` show how complete it is.
    """
    ind = lookup_indicator(conn, indicator)
    month = resolve_period(conn, period, ind["id"])
    rows = db.district_values(conn, ind["id"], month)
    reported = {row["id"] for row in rows}
    districts = db.list_districts(conn)

    if level is Level.district:
        values = [
            DataValue(org_unit=r["name"], org_unit_id=r["id"], value=number(r["value"]))
            for r in rows
        ]
    else:
        nat = db.national_unit(conn)
        values = (
            [
                DataValue(
                    org_unit=nat["name"] if nat else "National",
                    org_unit_id=nat["id"] if nat else "",
                    value=number(sum(r["value"] for r in rows)),
                )
            ]
            if rows
            else []
        )

    return DataResponse(
        indicator=ind["key"],
        indicator_name=ind["name"],
        period=month,
        level=level,
        values=values,
        districts_reported=len(reported),
        districts_expected=len(districts),
        missing_districts=[d["name"] for d in districts if d["id"] not in reported],
    )


@router.get("/completeness", response_model=CompletenessResponse)
def get_completeness(conn: Conn, period: OptionalPeriod = None) -> CompletenessResponse:
    """Per district, the % of expected data elements (our indicators) that were reported."""
    month = resolve_period(conn, period)
    rates: dict[str, dict[str, float]] = {}
    for row in db.reporting_rates(conn, month):
        rates.setdefault(row["org_unit_id"], {})[row["dataset_name"]] = row["rate"]

    districts = [
        DistrictCompleteness(
            district=row["name"],
            district_id=row["id"],
            reported=row["reported"],
            expected=row["expected"],
            completeness_pct=round(100 * row["reported"] / row["expected"], 1),
            missing=sorted(row["missing"].split(",")) if row["missing"] else [],
            reporting_rates=rates.get(row["id"], {}),
        )
        for row in db.completeness(conn, month)
    ]
    expected = sum(d.expected for d in districts)
    overall = round(100 * sum(d.reported for d in districts) / expected, 1) if expected else 0.0
    return CompletenessResponse(
        period=month,
        expected_per_district=districts[0].expected if districts else 0,
        overall_completeness_pct=overall,
        districts=districts,
    )


@router.post("/flag", response_model=FlagOut, status_code=status.HTTP_201_CREATED)
def create_flag(conn: Conn, flag: FlagIn) -> FlagOut:
    """Record a data quality concern for a district, indicator and month.

    The month does not need to hold data: a flag is often raised because it does not.
    """
    district = db.find_district(conn, flag.district)
    if district is None:
        raise not_found(f"Unknown district '{flag.district}'")
    ind = lookup_indicator(conn, flag.indicator)
    row = db.insert_flag(conn, district["id"], ind["id"], flag.period, flag.reason)
    return FlagOut(
        id=row["id"],
        district=district["name"],
        indicator=ind["key"],
        period=row["period"],
        reason=row["reason"],
        created_at=row["created_at"],
    )
