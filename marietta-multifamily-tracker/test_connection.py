#!/usr/bin/env python3
"""Test the Postgres connection Carlos shared. Reads DATABASE_URL from .env — never hardcode it."""
import os, sys
try:
    from dotenv import load_dotenv
    from pathlib import Path
    load_dotenv(Path(__file__).parent / ".env")
except ImportError:
    pass

url = os.environ.get("DATABASE_URL", "").strip()
if not url:
    sys.exit("DATABASE_URL is not set. Copy .env.example to .env and paste Carlos's connection string there.")

import psycopg2
conn = psycopg2.connect(url)
cur = conn.cursor()
cur.execute("SELECT version();")
print(cur.fetchone()[0])
cur.execute("SELECT table_schema, table_name FROM information_schema.tables WHERE table_schema='public' ORDER BY table_name;")
rows = cur.fetchall()
print(f"\nPublic tables ({len(rows)}):")
for r in rows:
    print(" -", r[1])
if not rows:
    print(" (none yet — starter schema still needs to be applied)")
cur.close(); conn.close()
print("\nConnection OK.")
