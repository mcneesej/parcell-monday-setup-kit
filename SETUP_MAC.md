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

## 7. 48-month outputs included in this kit (Nov 29)
The live demo above still runs 24 months. These finished 48-month files are in `marietta-multifamily-tracker/output/` as evidence — do not overwrite them before Monday. Copy the `output` folder to `output-48mo-backup` before your live run, since a 24-month `--full` run will replace `multifamily_parcels.csv` with the 2-case version.

- Marietta (Nov 29, 2022–Nov 29, 2026, 204 meetings): `multifamily_parcels.csv` (3 into-multifamily cases — Z2023-13 2360 Delk Rd, Z2025-05 950 Hudson Rd, Z2026-05 890 Canton Rd — plus 3 review rows), `excluded_cases.csv` (106 screened out), `review_queue.csv` (3 rows, incl. the two MXD cases Z2023-05/Z2023-06).
- Decatur (Nov 29, 2022–Nov 29, 2026): `Decatur_GA_Rezoning_Pull_2022-11-29_to_2026-11-29.csv` (104 rows) and `Decatur_GA_Multifamily_Screen_2022-11-29_to_2026-11-29.csv` (17 rows; exactly 1 rezoning into a multifamily district — Oakhurst Center, 232 East Lake Dr).
- Gwinnett (Nov 25, 2022–Nov 25, 2026, unincorporated only, 105 meetings): `Gwinnett_Rezoning_2022-11-25_2026-11-25_48mo.csv` (863 appearance rows) and `Gwinnett_Rezoning_2022-11-25_2026-11-25_48mo_distinct_cases.csv` (278 distinct cases).

The Gwinnett tracker code is in the sibling `gwinnett-rezoning-tracker/` folder (`gwinnett_rez_tracker.py` + README + its own `output/` copies), so both Marietta and Gwinnett are rerunnable. Decatur is a verified pull with the multifamily screen run over it, not yet a tracker.

To reproduce the Marietta 48-month run instead:
```bash
.venv/bin/python marietta_mf_tracker.py --since 2022-11-29 --until 2026-11-29 --full
```

## Troubleshooting
- `psycopg2` error → you installed requirements.txt not requirements-postgres.txt.
- SSL error → keep `?sslmode=require` on the end of the string.
- VS Code terminal won't open → use Terminal.app instead; same commands.
- Command+Shift+P does nothing → click in the editor first, then try again.
