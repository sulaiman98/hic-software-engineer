"""REST API over the health data extracted by task1/extract.py.

Run from the repository root:
    uvicorn task2.api.main:app --reload
Dashboard (Task 3):         http://127.0.0.1:8000/
Interactive documentation:  http://127.0.0.1:8000/docs

This file only builds the app. The endpoints are in routes.py, the SQL in db.py
and the JSON models in schemas.py.
"""

from pathlib import Path

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

from .routes import router

FRONTEND_DIR = Path(__file__).resolve().parents[2] / "task3" / "frontend"

app = FastAPI(
    title="HIC health indicators API",
    version="1.0.0",
    description="Monthly district data for three DHIS2 indicators (Sierra Leone demo).",
)
app.include_router(router)

# Mounted last, so the API routes above are matched first and every other
# path falls through to the Task 3 page. Same origin, so no CORS is needed.
app.mount("/", StaticFiles(directory=FRONTEND_DIR, html=True), name="frontend")
