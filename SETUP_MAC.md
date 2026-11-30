# Parcell Monday Setup — Mac + VS Code

Goal: run your Marietta tracker locally (not via an agent), load 24 months to Postgres, query in SQL.

## 0. Get the files on this Mac
Unzip this kit. In VS Code: File → Open Folder → `marietta-multifamily-tracker`.

## 1. Python (one time)
In VS Code terminal (Terminal → New Terminal, or Ctrl+`):
```bash
python3 --version
```
Need 3.11+. If missing: install from python.org or `brew install python@3.12`.

## 2. Virtual environment + packages
```bash
cd marietta-multifamily-tracker
python3 -m venv .venv
.venv/bin/pip install -r requirements-postgres.txt
```
In VS Code: Cmd+Shift+P → "Python: Select Interpreter" → pick `.venv/bin/python`.

## 3. Connection string (private)
```bash
cp .env.example .env
```
Open `.env` and paste Carlos's full `postgres://...` string after `DATABASE_URL=`.
Add `.env` to `.gitignore`. Do not screenshot it.

Test it:
```bash
.venv/bin/python test_connection.py
```
You should see the Postgres version + table list. If it says no public tables, the starter schema hasn't been applied yet — ask Carlos on Monday which DDL to run first.

## 4. Run YOUR tracker — 24 months
```bash
.venv/bin/python marietta_mf_tracker.py --dry-run
.venv/bin/python marietta_mf_tracker.py --since 2024-11-25 --until 2026-11-25 --full
```
Check `output/multifamily_parcels.csv` — expect Z2025-05 (950 Hudson Rd) + Z2026-05 (890 Canton Rd, the Preswick case).

## 5. Load to Postgres + SQL
```bash
.venv/bin/python load_to_postgres.py
```
Then in TablePlus/DBeaver (or `psql "$DATABASE_URL"`):
```sql
SELECT jurisdiction, count(*) FROM rezoning_cases GROUP BY 1;
SELECT * FROM rezoning_cases ORDER BY action_date;
SELECT screen_result, count(*) FROM rezoning_cases GROUP BY 1;
```

## 6. Before Monday, also have ready
- Decatur + Gwinnett: same pattern, different AgendaCenter/categories — note the per-city differences out loud.
- The starter schema Carlos pasted — save it as `schema.sql` in this folder.
- Docker Desktop installed as backup (only if Carlos wants a local DB).

## Troubleshooting
- `psycopg2` error → you installed requirements.txt not requirements-postgres.txt.
- SSL error → keep `?sslmode=require` on the end of the string.
- VS Code terminal won't open → use Terminal.app instead; same commands.
- Command+Shift+P does nothing → click in the editor first, then try again.
