-- ============================================================
-- schema.sql — Marietta multifamily tracker (Parcell)
-- Source file : output/all_cases.json  (112 rows, 48-month run:
--               Nov 29, 2022 – Nov 29, 2026, 204 PC/CC meetings)
-- Producer    : marietta_mf_tracker.py (deterministic, non-AI ETL;
--               enumerates every PC + City Council meeting from
--               AgendaCenter, screens on REQUESTED zoning)
-- Screen      : Set 1 = rezoning INTO multifamily
--               (PRD-MF / RM-* / RHR). screen_result values:
--               MULTIFAMILY | REVIEW - MF product, non-MF district
--               | REVIEW - SET 2 CANDIDATE (out of MF) | EXCLUDED
-- Notes       : Dates/hearings kept as TEXT (source formats vary:
--               '2026-03-11', '03/18/2026', 'Wednesday, March 31,
--               2026 – 6:00 pm'). meetings[] / actions[] kept as
--               JSONB so no packet evidence is lost.
--               meetings[] item: {body, date, agenda_id, packet_url}
--               actions[]  item: {body, date, outcome, vote,
--                                 ordinance, evidence}
-- ============================================================

-- Postgres (Prisma Postgres / local) --------------------------
CREATE TABLE IF NOT EXISTS all_cases (
    case_no              TEXT PRIMARY KEY,
    legistar_no          TEXT,
    applicant_title      TEXT,
    address              TEXT,
    acres                TEXT,
    existing_zoning      TEXT,
    requested_zoning     TEXT,
    ward                 TEXT,
    reason               TEXT,
    future_land_use      TEXT,
    staff_analysis_date  TEXT,
    application_form_date TEXT,
    pc_hearing           TEXT,
    cc_hearing           TEXT,
    evidence             TEXT,
    meetings             JSONB NOT NULL DEFAULT '[]'::jsonb,
    actions              JSONB NOT NULL DEFAULT '[]'::jsonb,
    screen_result        TEXT NOT NULL,
    exclude_reason       TEXT,
    jurisdiction         TEXT NOT NULL DEFAULT 'Marietta',
    loaded_at            TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_all_cases_screen
    ON all_cases (screen_result);
CREATE INDEX IF NOT EXISTS idx_all_cases_requested
    ON all_cases (requested_zoning);

-- Example SELECTs (Postgres) ----------------------------------
-- Multifamily headline:
--   SELECT case_no, address, existing_zoning, requested_zoning
--   FROM all_cases WHERE screen_result = 'MULTIFAMILY'
--   ORDER BY case_no;
-- The two MXD review cases:
--   SELECT case_no, address, existing_zoning, requested_zoning
--   FROM all_cases
--   WHERE case_no IN ('Z2023-05', 'Z2023-06') ORDER BY case_no;
-- Excluded with reasons:
--   SELECT case_no, address, requested_zoning, exclude_reason
--   FROM all_cases WHERE screen_result = 'EXCLUDED'
--   ORDER BY case_no;

-- Snowflake equivalent (run instead of the Postgres DDL) ------
-- CREATE TABLE IF NOT EXISTS ALL_CASES (
--     CASE_NO STRING PRIMARY KEY,
--     LEGISTAR_NO STRING,
--     APPLICANT_TITLE STRING,
--     ADDRESS STRING,
--     ACRES STRING,
--     EXISTING_ZONING STRING,
--     REQUESTED_ZONING STRING,
--     WARD STRING,
--     REASON STRING,
--     FUTURE_LAND_USE STRING,
--     STAFF_ANALYSIS_DATE STRING,
--     APPLICATION_FORM_DATE STRING,
--     PC_HEARING STRING,
--     CC_HEARING STRING,
--     EVIDENCE STRING,
--     MEETINGS VARIANT,
--     ACTIONS VARIANT,
--     SCREEN_RESULT STRING NOT NULL,
--     EXCLUDE_REASON STRING,
--     JURISDICTION STRING DEFAULT 'Marietta',
--     LOADED_AT TIMESTAMP_TZ DEFAULT CURRENT_TIMESTAMP()
-- );
