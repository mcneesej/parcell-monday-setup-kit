-- =============================================================================
-- Marietta, GA — Multifamily Rezoning Tracker (Set 1: INTO multifamily)
-- PostgreSQL translation of marietta_mf_tracker.py
--
-- What moved to SQL:
--   * state.json            -> meetings.processed_at
--   * all_cases.json        -> cases / case_meetings / case_actions tables
--   * is_mf_district(), norm_district()  -> SQL functions
--   * meeting window + Work Session/Committee filter -> meetings_to_process()
--   * dedupe-by-case merge (fill blanks only)        -> merge_case_hits()
--   * Set 1 screen (MULTIFAMILY / REVIEW / EXCLUDED) -> case_screen view
--   * multifamily_parcels.csv, excluded_cases.csv, review_queue.csv -> views
--   * load_to_postgres()    -> sync_rezoning_cases()
--
-- What SQL cannot do (stays in Python or another client):
--   * HTTP fetching of AgendaCenter pages / PDFs, and PDF text extraction.
--   * The regex parsing of packet text into case hits (steps 3-4, 8).
--   A client inserts its parsed rows into case_hits_stage / case_actions,
--   then calls merge_case_hits() and reads the views below.
-- =============================================================================

BEGIN;

-- -----------------------------------------------------------------------------
-- District helpers
-- -----------------------------------------------------------------------------

-- norm_district: upper-case, '_' -> '-', drop anything that is not A-Z 0-9 '-'.
CREATE OR REPLACE FUNCTION norm_district(raw TEXT)
RETURNS TEXT LANGUAGE sql IMMUTABLE AS $$
    SELECT NULLIF(
             regexp_replace(replace(upper(btrim(raw)), '_', '-'), '[^A-Z0-9\-]', '', 'g'),
             '')
$$;

-- is_mf_district: PRD-MF, RHR, or anything starting with RM (RM-8, RM-12, ...).
-- PRD-SF is single-family in Marietta (even townhomes) and is NOT included.
CREATE OR REPLACE FUNCTION is_mf_district(code TEXT)
RETURNS BOOLEAN LANGUAGE sql IMMUTABLE AS $$
    SELECT CASE
             WHEN code IS NULL OR btrim(code) = '' THEN FALSE
             ELSE (
               replace(replace(upper(btrim(code)), '_', '-'), ' ', '') IN ('PRD-MF', 'RHR')
               OR replace(replace(upper(btrim(code)), '_', '-'), ' ', '') LIKE 'RM%'
             )
           END
$$;

-- Reason-for-request mentions multifamily product?
-- (Reason only — the evidence snippet contains district long names that
--  would false-positive every out-of-MF case.)
CREATE OR REPLACE FUNCTION is_mf_product(reason TEXT)
RETURNS BOOLEAN LANGUAGE sql IMMUTABLE AS $$
    SELECT COALESCE(lower(reason) ~ '(multifamily|multi-family|apartment)', FALSE)
$$;

-- -----------------------------------------------------------------------------
-- Step 1: meetings (replaces Meeting dataclass + state.json)
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS meetings (
    agenda_id     TEXT PRIMARY KEY,                 -- e.g. _03312026-2910
    body          TEXT NOT NULL
                  CHECK (body IN ('Planning Commission', 'City Council')),
    meeting_date  DATE NOT NULL,
    packet_url    TEXT NOT NULL,
    minutes_url   TEXT,
    title_hint    TEXT NOT NULL DEFAULT '',
    processed_at  TIMESTAMPTZ                       -- NULL = not yet processed
);

-- Meetings in the window that still need processing.
-- p_full = TRUE ignores processed state (the --full flag).
CREATE OR REPLACE FUNCTION meetings_to_process(
    p_since DATE DEFAULT (current_date - 9 * 30),
    p_until DATE DEFAULT current_date,
    p_full  BOOLEAN DEFAULT FALSE)
RETURNS SETOF meetings LANGUAGE sql STABLE AS $$
    SELECT *
    FROM meetings m
    WHERE m.meeting_date BETWEEN p_since AND p_until
      AND m.title_hint NOT LIKE '%Work Session%'
      AND m.title_hint NOT LIKE '%Agenda Review%'
      AND m.title_hint NOT LIKE '%Committee%'
      AND (p_full OR m.processed_at IS NULL)
    ORDER BY m.meeting_date
$$;

-- -----------------------------------------------------------------------------
-- Steps 3-4: cases (replaces CaseHit + all_cases.json)
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS cases (
    case_no                TEXT PRIMARY KEY CHECK (case_no ~ '^Z\d{4}-\d{2}$'),
    legistar_no            TEXT,
    applicant_title        TEXT,
    address                TEXT,
    acres                  TEXT,
    existing_zoning        TEXT,
    requested_zoning       TEXT,
    ward                   TEXT,
    reason                 TEXT,
    future_land_use        TEXT,
    staff_analysis_date    TEXT,   -- three distinct dates: never conflate
    application_form_date  TEXT,
    pc_hearing             TEXT,
    cc_hearing             TEXT,
    evidence               TEXT
);

-- Which meetings each case appeared on (CaseHit.meetings)
CREATE TABLE IF NOT EXISTS case_meetings (
    case_no    TEXT REFERENCES cases(case_no) ON DELETE CASCADE,
    agenda_id  TEXT REFERENCES meetings(agenda_id) ON DELETE CASCADE,
    PRIMARY KEY (case_no, agenda_id)
);

-- Step 8: actions parsed from minutes (CaseHit.actions)
CREATE TABLE IF NOT EXISTS case_actions (
    case_no    TEXT REFERENCES cases(case_no) ON DELETE CASCADE,
    agenda_id  TEXT REFERENCES meetings(agenda_id) ON DELETE CASCADE,
    outcome    TEXT,
    vote       TEXT CHECK (vote IS NULL OR vote ~ '^\d+-\d+-\d+$'),
    ordinance  TEXT,
    evidence   TEXT,
    PRIMARY KEY (case_no, agenda_id)
);

-- Staging: one row per case hit extracted from one meeting's packet.
CREATE TABLE IF NOT EXISTS case_hits_stage (
    agenda_id              TEXT,
    case_no                TEXT NOT NULL,
    legistar_no            TEXT,
    applicant_title        TEXT,
    address                TEXT,
    acres                  TEXT,
    existing_zoning        TEXT,
    requested_zoning       TEXT,
    ward                   TEXT,
    reason                 TEXT,
    future_land_use        TEXT,
    staff_analysis_date    TEXT,
    application_form_date  TEXT,
    pc_hearing             TEXT,
    cc_hearing             TEXT,
    evidence               TEXT
);

-- -----------------------------------------------------------------------------
-- Step 9: dedupe by case number; a later hit only fills blank fields
-- -----------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION merge_case_hits()
RETURNS INTEGER LANGUAGE plpgsql AS $$
DECLARE
    n INTEGER;
BEGIN
    -- Python's extract_cases() drops historical references with neither a
    -- Legistar number nor a requested district; apply the same rule here.
    DELETE FROM case_hits_stage
    WHERE NULLIF(legistar_no, '') IS NULL
      AND NULLIF(requested_zoning, '') IS NULL;

    -- Normalise district codes coming in from the client
    UPDATE case_hits_stage
    SET existing_zoning  = norm_district(existing_zoning),
        requested_zoning = norm_district(requested_zoning);

    -- Insert/merge; earliest meeting's hit wins each field
    INSERT INTO cases AS c (
        case_no, legistar_no, applicant_title, address, acres,
        existing_zoning, requested_zoning, ward, reason, future_land_use,
        staff_analysis_date, application_form_date, pc_hearing, cc_hearing, evidence)
    SELECT DISTINCT ON (s.case_no)
           s.case_no, s.legistar_no, s.applicant_title, s.address, s.acres,
           s.existing_zoning, s.requested_zoning, s.ward, s.reason,
           s.future_land_use, s.staff_analysis_date, s.application_form_date,
           s.pc_hearing, s.cc_hearing, s.evidence
    FROM case_hits_stage s
    LEFT JOIN meetings m USING (agenda_id)
    WHERE s.case_no LIKE 'Z%'
    ORDER BY s.case_no, m.meeting_date
    ON CONFLICT (case_no) DO UPDATE SET
        legistar_no           = COALESCE(NULLIF(c.legistar_no, ''),           EXCLUDED.legistar_no),
        applicant_title       = COALESCE(NULLIF(c.applicant_title, ''),       EXCLUDED.applicant_title),
        address               = COALESCE(NULLIF(c.address, ''),               EXCLUDED.address),
        acres                 = COALESCE(NULLIF(c.acres, ''),                 EXCLUDED.acres),
        existing_zoning       = COALESCE(NULLIF(c.existing_zoning, ''),       EXCLUDED.existing_zoning),
        requested_zoning      = COALESCE(NULLIF(c.requested_zoning, ''),      EXCLUDED.requested_zoning),
        ward                  = COALESCE(NULLIF(c.ward, ''),                  EXCLUDED.ward),
        reason                = COALESCE(NULLIF(c.reason, ''),                EXCLUDED.reason),
        future_land_use       = COALESCE(NULLIF(c.future_land_use, ''),       EXCLUDED.future_land_use),
        staff_analysis_date   = COALESCE(NULLIF(c.staff_analysis_date, ''),   EXCLUDED.staff_analysis_date),
        application_form_date = COALESCE(NULLIF(c.application_form_date, ''), EXCLUDED.application_form_date),
        pc_hearing            = COALESCE(NULLIF(c.pc_hearing, ''),            EXCLUDED.pc_hearing),
        cc_hearing            = COALESCE(NULLIF(c.cc_hearing, ''),            EXCLUDED.cc_hearing),
        evidence              = COALESCE(NULLIF(c.evidence, ''),              EXCLUDED.evidence);
    GET DIAGNOSTICS n = ROW_COUNT;

    -- Link cases to the meetings they appeared on
    INSERT INTO case_meetings (case_no, agenda_id)
    SELECT DISTINCT s.case_no, s.agenda_id
    FROM case_hits_stage s
    JOIN meetings m USING (agenda_id)
    WHERE s.case_no LIKE 'Z%'
    ON CONFLICT DO NOTHING;

    -- Mark those meetings processed (state.json equivalent)
    UPDATE meetings SET processed_at = now()
    WHERE agenda_id IN (SELECT agenda_id FROM case_hits_stage)
      AND processed_at IS NULL;

    TRUNCATE case_hits_stage;
    RETURN n;
END;
$$;

-- -----------------------------------------------------------------------------
-- Set 1 screen
-- -----------------------------------------------------------------------------
CREATE OR REPLACE VIEW case_screen AS
SELECT c.*,
       CASE
         WHEN is_mf_district(c.requested_zoning) THEN 'MULTIFAMILY'
         WHEN is_mf_district(c.existing_zoning)  THEN 'REVIEW - SET 2 CANDIDATE (out of MF)'
         WHEN is_mf_product(c.reason)            THEN 'REVIEW - MF product, non-MF district'
         ELSE 'EXCLUDED'
       END AS screen_result,
       CASE
         WHEN is_mf_district(c.requested_zoning) THEN ''
         WHEN is_mf_district(c.existing_zoning) THEN
           'SET 2 CANDIDATE: rezoned OUT of multifamily ('
           || c.existing_zoning || ' -> ' || COALESCE(NULLIF(c.requested_zoning, ''), '?')
           || ') — belongs to the out-of-MF screen, not Set 1'
         WHEN is_mf_product(c.reason) THEN
           'MF-sounding product but requested district is '
           || COALESCE(NULLIF(c.requested_zoning, ''), 'unknown') || ' — human review'
         ELSE
           'requested district ' || COALESCE(NULLIF(c.requested_zoning, ''), 'unknown')
           || ' is not a multifamily district (PRD-MF/RM-*/RHR)'
       END AS exclude_reason
FROM cases c;

-- Flattened meetings / actions columns, as in write_csv()
CREATE OR REPLACE VIEW case_flat AS
SELECT s.*,
       (SELECT string_agg(m.meeting_date || ' ' || m.body, '; ' ORDER BY m.meeting_date)
          FROM case_meetings cm JOIN meetings m USING (agenda_id)
         WHERE cm.case_no = s.case_no)                                  AS meetings,
       (SELECT string_agg(m.packet_url, '; ' ORDER BY m.meeting_date)
          FROM case_meetings cm JOIN meetings m USING (agenda_id)
         WHERE cm.case_no = s.case_no)                                  AS packet_urls,
       (SELECT string_agg(
                 m.meeting_date || ' ' || m.body || ': '
                 || COALESCE(a.outcome, '?')
                 || ' vote='  || COALESCE(a.vote, '?')
                 || ' ord='   || COALESCE(a.ordinance, '?'),
                 '; ' ORDER BY m.meeting_date)
          FROM case_actions a JOIN meetings m USING (agenda_id)
         WHERE a.case_no = s.case_no)                                   AS actions
FROM case_screen s;

-- multifamily_parcels.csv : register + review queue, flagged by screen_result
CREATE OR REPLACE VIEW multifamily_parcels AS
SELECT * FROM case_flat
WHERE screen_result <> 'EXCLUDED'
ORDER BY case_no;

-- excluded_cases.csv
CREATE OR REPLACE VIEW excluded_cases AS
SELECT * FROM case_flat
WHERE screen_result = 'EXCLUDED'
ORDER BY case_no;

-- review_queue.csv
CREATE OR REPLACE VIEW review_queue AS
SELECT * FROM case_flat
WHERE screen_result LIKE 'REVIEW%'
ORDER BY case_no;

-- -----------------------------------------------------------------------------
-- load_to_postgres(): publish register + review rows to rezoning_cases
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS rezoning_cases (
    case_number       TEXT PRIMARY KEY,
    jurisdiction      TEXT,
    address           TEXT,
    existing_zoning   TEXT,
    requested_zoning  TEXT,
    application_date  TEXT,
    action_date       TEXT,
    body              TEXT,
    action            TEXT,
    screen_result     TEXT,
    source_url        TEXT,
    loaded_at         TIMESTAMPTZ DEFAULT now()
);

CREATE OR REPLACE FUNCTION sync_rezoning_cases(p_jurisdiction TEXT DEFAULT 'Marietta')
RETURNS INTEGER LANGUAGE plpgsql AS $$
DECLARE
    n INTEGER;
BEGIN
    INSERT INTO rezoning_cases AS r (
        case_number, jurisdiction, address, existing_zoning, requested_zoning,
        application_date, action_date, body, action, screen_result, source_url)
    SELECT p.case_no,
           p_jurisdiction,
           p.address,
           p.existing_zoning,
           p.requested_zoning,
           COALESCE(NULLIF(p.application_form_date, ''), p.staff_analysis_date),
           la.meeting_date::TEXT,
           la.body,
           la.outcome,
           p.screen_result,
           p.packet_urls
    FROM multifamily_parcels p
    LEFT JOIN LATERAL (           -- most recent action for the case
        SELECT m.meeting_date, m.body, a.outcome
        FROM case_actions a JOIN meetings m USING (agenda_id)
        WHERE a.case_no = p.case_no
        ORDER BY m.meeting_date DESC
        LIMIT 1
    ) la ON TRUE
    ON CONFLICT (case_number) DO UPDATE SET
        jurisdiction     = EXCLUDED.jurisdiction,
        address          = EXCLUDED.address,
        existing_zoning  = EXCLUDED.existing_zoning,
        requested_zoning = EXCLUDED.requested_zoning,
        application_date = EXCLUDED.application_date,
        action_date      = EXCLUDED.action_date,
        body             = EXCLUDED.body,
        action           = EXCLUDED.action,
        screen_result    = EXCLUDED.screen_result,
        source_url       = EXCLUDED.source_url,
        loaded_at        = now();
    GET DIAGNOSTICS n = ROW_COUNT;
    RETURN n;
END;
$$;

COMMIT;

-- =============================================================================
-- Typical run (after the client has inserted meetings, staged hits, actions):
--
--   SELECT * FROM meetings_to_process('2026-02-25', '2026-11-25');  -- --dry-run
--   SELECT merge_case_hits();
--   SELECT case_no, address, existing_zoning, requested_zoning,
--          application_form_date, staff_analysis_date
--     FROM case_screen WHERE screen_result = 'MULTIFAMILY' ORDER BY case_no;
--   SELECT screen_result, count(*) FROM case_screen GROUP BY 1;
--   SELECT sync_rezoning_cases('Marietta');
--
-- Export to CSV from psql:
--   \copy (SELECT * FROM multifamily_parcels) TO 'output/multifamily_parcels.csv' CSV HEADER
--   \copy (SELECT * FROM excluded_cases)      TO 'output/excluded_cases.csv'      CSV HEADER
--   \copy (SELECT * FROM review_queue)        TO 'output/review_queue.csv'        CSV HEADER
-- =============================================================================

Select from * all_cases.json

Select from all_cases.json where outcome = approved
Select from all_cases.json where outcome = denied

Select from all_cases.json where ScreenResult = approved
Select from all_cases.json where ScreenResult = 