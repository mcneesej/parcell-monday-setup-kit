#!/usr/bin/env python3
"""
Load output/multifamily_parcels.csv into Postgres.

This is the bridge Carlos asked for: your tracker already produces the CSV;
this writes the same rows to the database so you can answer in SQL.
It creates a table `rezoning_cases` if it doesn't exist (extend it to match
Carlos's starter schema once you have it), then upserts by case_number.

Usage:
  .venv/bin/python load_to_postgres.py
  .venv/bin/python load_to_postgres.py --csv output/multifamily_parcels.csv
"""
import argparse, csv, os, sys
from pathlib import Path
try:
    from dotenv import load_dotenv
    from pathlib import Path
    load_dotenv(Path(__file__).parent / ".env")
except ImportError:
    pass
import psycopg2
from psycopg2.extras import execute_values

DDL = """
CREATE TABLE IF NOT EXISTS rezoning_cases (
    case_number TEXT PRIMARY KEY,
    jurisdiction TEXT,
    address TEXT,
    existing_zoning TEXT,
    requested_zoning TEXT,
    application_date TEXT,
    action_date TEXT,
    body TEXT,
    action TEXT,
    screen_result TEXT,
    source_url TEXT,
    loaded_at TIMESTAMPTZ DEFAULT now()
);
"""

def pick(row, *names):
    for n in names:
        for k, v in row.items():
            if k.strip().lower() == n.lower() and v:
                return v.strip()
    return None

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--csv", default="output/multifamily_parcels.csv")
    ap.add_argument("--jurisdiction", default="Marietta")
    args = ap.parse_args()
    url = os.environ.get("DATABASE_URL", "").strip()
    if not url:
        sys.exit("DATABASE_URL is not set. Copy .env.example to .env first.")
    path = Path(args.csv)
    if not path.exists():
        sys.exit(f"CSV not found: {path} — run marietta_mf_tracker.py first.")
    with path.open(newline="", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    print(f"Read {len(rows)} rows from {path}")
    if rows:
        print("Columns:", list(rows[0].keys()))
    conn = psycopg2.connect(url)
    cur = conn.cursor()
    cur.execute(DDL)
    values = []
    for r in rows:
        values.append((
            pick(r, "case_number", "case_no", "case", "case #"),
            args.jurisdiction,
            pick(r, "address", "property", "location"),
            pick(r, "existing_zoning", "from_zoning", "existing"),
            pick(r, "requested_zoning", "to_zoning", "requested"),
            pick(r, "application_date", "form_date", "submitted_date"),
            pick(r, "action_date", "approval_date", "cc_date"),
            pick(r, "body", "board"),
            pick(r, "action", "result", "vote"),
            pick(r, "screen_result", "screen"),
            pick(r, "source_url", "packet_url", "url"),
        ))
    values = [v for v in values if v[0]]
    if values:
        execute_values(cur, """
            INSERT INTO rezoning_cases
              (case_number, jurisdiction, address, existing_zoning, requested_zoning,
               application_date, action_date, body, action, screen_result, source_url)
            VALUES %s
            ON CONFLICT (case_number) DO UPDATE SET
              jurisdiction=EXCLUDED.jurisdiction, address=EXCLUDED.address,
              existing_zoning=EXCLUDED.existing_zoning, requested_zoning=EXCLUDED.requested_zoning,
              application_date=EXCLUDED.application_date, action_date=EXCLUDED.action_date,
              body=EXCLUDED.body, action=EXCLUDED.action,
              screen_result=EXCLUDED.screen_result, source_url=EXCLUDED.source_url,
              loaded_at=now();
        """, values)
    conn.commit()
    cur.execute("SELECT count(*) FROM rezoning_cases;")
    print("Rows in rezoning_cases:", cur.fetchone()[0])
    cur.close(); conn.close()
    print("Load complete. Try: SELECT jurisdiction, count(*) FROM rezoning_cases GROUP BY 1;")

if __name__ == "__main__":
    main()
