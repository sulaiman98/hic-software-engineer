"""REST API over the health data extracted by task1/extract.py.

Run from the repository root:
    uvicorn task2.api.main:app --reload
Interactive documentation: http://127.0.0.1:8000/docs

This file only builds the app. The endpoints are in routes.py, the SQL in db.py
and the JSON models in schemas.py.
"""

from fastapi import FastAPI

from .routes import router

app = FastAPI(
    title="HIC health indicators API",
    version="1.0.0",
    description="Monthly district data for three DHIS2 indicators (Sierra Leone demo).",
)
app.include_router(router)
