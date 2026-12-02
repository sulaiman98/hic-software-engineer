-- HIC database schema (SQLite).
-- Applied automatically by task1/extract.py on every run; every statement is
-- idempotent (IF NOT EXISTS), so running it again changes nothing.
--
-- Ids are DHIS2 UIDs (11 characters), so rows can always be traced back to
-- the source system. Periods are DHIS2 monthly periods: 'YYYYMM'.

-- Health indicators we extract (one DHIS2 data element each).
CREATE TABLE IF NOT EXISTS indicators (
    id             TEXT PRIMARY KEY,          -- DHIS2 data element UID
    key            TEXT NOT NULL UNIQUE,      -- short name used by the API: 'malaria'
    code           TEXT,                      -- DHIS2 code, e.g. 'DE_358918'
    name           TEXT NOT NULL,             -- DHIS2 display name
    programme_area TEXT NOT NULL,             -- 'Malaria', 'Maternal health', ...
    dataset_id     TEXT NOT NULL,             -- monthly data set (form) it is reported on
    dataset_name   TEXT NOT NULL
);

-- Organisation units: the national root (level 1) and its districts (level 2).
CREATE TABLE IF NOT EXISTS org_units (
    id        TEXT PRIMARY KEY,
    name      TEXT NOT NULL,
    level     INTEGER NOT NULL,               -- 1 = national, 2 = district
    parent_id TEXT REFERENCES org_units(id)
);

-- One value per indicator, district and month.
-- The primary key makes loads idempotent: re-running updates rows in place.
CREATE TABLE IF NOT EXISTS data_values (
    indicator_id TEXT NOT NULL REFERENCES indicators(id),
    org_unit_id  TEXT NOT NULL REFERENCES org_units(id),
    period       TEXT NOT NULL CHECK (length(period) = 6),
    value        REAL NOT NULL,
    extracted_at TEXT NOT NULL,               -- ISO-8601 UTC timestamp
    PRIMARY KEY (indicator_id, org_unit_id, period)
);
CREATE INDEX IF NOT EXISTS idx_data_values_period ON data_values (period, org_unit_id);

-- DHIS2 reporting rate (% of facilities that submitted the form) per data set,
-- district and month. Source for completeness in Task 2.
CREATE TABLE IF NOT EXISTS reporting_rates (
    dataset_id   TEXT NOT NULL,
    org_unit_id  TEXT NOT NULL REFERENCES org_units(id),
    period       TEXT NOT NULL CHECK (length(period) = 6),
    rate         REAL NOT NULL,               -- percent, usually 0-100
    extracted_at TEXT NOT NULL,
    PRIMARY KEY (dataset_id, org_unit_id, period)
);

-- What each run fetched, month by month: 'ok' (all districts), 'partial'
-- (some districts), 'empty' (no data) or 'failed' (request error).
CREATE TABLE IF NOT EXISTS extraction_log (
    id        INTEGER PRIMARY KEY,            -- SQLite auto-assigns (use SERIAL on Postgres)
    run_id    TEXT NOT NULL,
    period    TEXT NOT NULL,
    source    TEXT NOT NULL,                  -- e.g. 'values:malaria', 'rate:Morbidity', 'all'
    status    TEXT NOT NULL CHECK (status IN ('ok', 'partial', 'empty', 'failed')),
    row_count INTEGER NOT NULL,
    message   TEXT,
    logged_at TEXT NOT NULL
);

-- Data quality flags raised through the Task 2 API (POST /flag).
CREATE TABLE IF NOT EXISTS flags (
    id           INTEGER PRIMARY KEY,
    org_unit_id  TEXT NOT NULL REFERENCES org_units(id),
    indicator_id TEXT NOT NULL REFERENCES indicators(id),
    period       TEXT NOT NULL CHECK (length(period) = 6),
    reason       TEXT NOT NULL,
    created_at   TEXT NOT NULL
);
