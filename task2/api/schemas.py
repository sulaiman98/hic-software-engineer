"""Pydantic models: the JSON that goes into and comes out of the API.

They also generate the interactive documentation at /docs.
"""

from enum import Enum
from typing import Annotated

from pydantic import BaseModel, Field, StringConstraints

# DHIS2 monthly period: four-digit year, month 01-12.
PERIOD_PATTERN = r"^\d{4}(0[1-9]|1[0-2])$"

Number = int | float  # counts come back as whole numbers, anything else as a float


class Level(str, Enum):
    district = "district"
    national = "national"


class Indicator(BaseModel):
    key: str = Field(examples=["malaria"], description="Short name used by the other endpoints")
    name: str = Field(examples=["Rapid diagnostic test for Malaria positive"])
    code: str | None = Field(examples=["DE_358918"])
    programme_area: str = Field(examples=["Malaria"])


class DataValue(BaseModel):
    org_unit: str = Field(examples=["Bo"])
    org_unit_id: str = Field(examples=["O6uvpzGd5pu"])
    value: Number


class DataResponse(BaseModel):
    indicator: str = Field(examples=["malaria"])
    indicator_name: str
    period: str = Field(examples=["202611"])
    level: Level
    values: list[DataValue] = Field(description="Empty when no district reported that month")
    districts_reported: int
    districts_expected: int
    missing_districts: list[str] = Field(
        description="Districts with no value; a national total excludes them"
    )


class DistrictCompleteness(BaseModel):
    district: str = Field(examples=["Bo"])
    district_id: str
    reported: int = Field(description="Indicators with a value this month")
    expected: int
    completeness_pct: float = Field(examples=[66.7])
    missing: list[str] = Field(examples=[["penta3"]], description="Indicator keys not reported")
    reporting_rates: dict[str, float] = Field(
        examples=[{"Morbidity": 92.3}],
        description="DHIS2 reporting rate (% of facilities that submitted the form), by data set",
    )


class CompletenessResponse(BaseModel):
    period: str
    expected_per_district: int
    overall_completeness_pct: float
    districts: list[DistrictCompleteness]


Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]


class FlagIn(BaseModel):
    district: Text = Field(examples=["Bo"], description="District name or DHIS2 UID")
    indicator: Text = Field(examples=["malaria"], description="Indicator key, name, code or UID")
    period: str = Field(pattern=PERIOD_PATTERN, examples=["202611"])
    reason: Annotated[str, StringConstraints(strip_whitespace=True, min_length=3, max_length=500)]


class FlagOut(BaseModel):
    id: int
    district: str
    indicator: str
    period: str
    reason: str
    created_at: str = Field(examples=["2026-12-03T10:15:00+00:00"])
