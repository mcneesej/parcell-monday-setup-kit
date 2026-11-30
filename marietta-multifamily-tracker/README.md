# Marietta Multifamily Rezoning Tracker — Set 1 (into multifamily)

Pulls every City of Marietta Planning Commission and City Council meeting in a
date window from the official AgendaCenter, extracts all rezoning cases, and
keeps only applications requesting a **multifamily district**: PRD-MF, RM-*
(RM-8, RM-12, ...), or RHR. PRD-SF counts as single-family in Marietta, even
for townhomes, and is excluded (logged, with the reason).

## Run it

```bash
cd marietta-multifamily-tracker
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt

# Last 9 months, incremental (only new meetings on re-runs)
.venv/bin/python marietta_mf_tracker.py

# The exact window from the Nov 25, 2026 analysis
.venv/bin/python marietta_mf_tracker.py --since 2026-02-25 --until 2026-11-25 --full

# Just list the meetings it would pull
.venv/bin/python marietta_mf_tracker.py --dry-run
```

## Outputs (`output/`)

| File | What it is |
|---|---|
| `multifamily_parcels.csv` | The register: one row per into-multifamily case — case/Legistar no., address, acres, existing → requested, ward, FLU, reason, application-form date, staff date, PC/CC hearings, meetings, actions (vote/ordinance), packet links |
| `multifamily_cases.json` | Same data with full meeting timeline and evidence snippets |
| `excluded_cases.csv` | Every other rezoning screened out, with the reason — your audit trail |
| `review_queue.csv` | Multifamily-sounding product but a non-MF requested district — needs a human look |
| `state.json` | Meetings already processed; delete it or pass `--full` to rebuild |

PDFs are cached in `cache/` so re-runs are fast and polite (1s delay, retries).

## Staying current

Run it after each PC/CC cycle (PC usually first Tuesday, CC the following
Wednesday). Incremental mode only downloads meetings not in `state.json`.
To schedule it, e.g. cron weekly:

```cron
0 8 * * 4  cd /path/to/marietta-multifamily-tracker && .venv/bin/python marietta_mf_tracker.py
```

## How the screen maps to the manual steps

1. Enumerate the full Z-case sequence from agendas — no keyword search first.
2. Screen on the **requested** zoning field (agenda title, then staff
   "REZONING APPLICATION ANALYSIS" block, which wins on conflict).
3. Confirm the product in the Reason for Request (units/apartments).
4. Date the application three ways: signed form date, staff analysis date,
   agenda print date. Marietta packets show no received stamp — for a
   filing-grade date, request the Development Services application log.
5. Track PC recommendation and CC final action separately from minutes
   (vote, ordinance number, tabled/denied/approved).
6. Log exclusions with reasons (PRD-SF townhomes, hotels, detailed plans
   under old rezonings, Cobb County cases — different jurisdiction).

## Known limits

- Scanned/image-only PDFs yield no text; the script flags them for manual check.
- Minutes lag agendas by days to weeks; a case may show a PC action before
  its CC action exists. Re-run to fill in.
- Agenda titles occasionally disagree with staff blocks (addresses, acreage);
  both are preserved in the evidence snippet — verify before citing.
- Set 2 (rezoned OUT of multifamily, e.g. Z2026-13 PRD-MF → NRC) is the mirror
  screen: filter on **existing** zoning in {PRD-MF, RM-*, RHR} and requested
  zoning outside that set. Not included here by design; `excluded_cases.csv`
  already contains the raw fields needed to build it.
