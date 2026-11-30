# Gwinnett County Rezoning Tracker

Deterministic pull of rezoning-related agenda items for **unincorporated
Gwinnett County, GA** from official gwinnettcounty.com meeting lists,
agendas, and minutes. Built for Jazmyne McNeese (Parcell interview prep),
patterned on `~/workspace/marietta-multifamily-tracker/`.

## What it does

1. Enumerates every meeting in the window from the official lists
   (Planning Commission board 24; Board of Commissioners board 52),
   one list page per year. No keyword search first.
2. Keeps PC Regular/Special meetings and BOC **Public Hearing** meetings
   only (Work/Business/Executive/Informal/Special/Invocation excluded).
3. Downloads each meeting's Agenda + Minutes PDFs (cached in `cache/`,
   sequential, validated — see fetch note below).
4. Parses rezoning-family cases with item number (PC agenda item like
   `F.1`, BOC GCID like `2026-0998`), title, and the minutes `{Action: ...}`
   outcome. Standalone SUP/TSP/variance items are excluded (SUPs counted
   in `run_report.json`).

   Case-number formats actually printed in 2022-2026 PDFs (all parsed):
   `RZC####-#####`, `RZM####-#####`, `RZR####-#####` (rezoning subtypes
   used through 2024, sharing one numeric sequence per year),
   `REZ####-#####` (2025 onward), `CIC####-#####` (change in conditions),
   `UDOA####-#####` (UDO text/map amendments). Excluded prefixes seen:
   SUP, TSP, and a handful of BRD/SNC/BDP references.
5. Writes one row per **appearance** (same case at PC + BOC = 2 rows),
   plus a one-row-per-case summary with BOC final status.

## Fetch note (important)

From this VM, `requests` and `curl` responses from gwinnettcounty.com
arrive truncated/corrupted (PDFs fail to parse; list pages lose rows),
while `wget` delivers complete files. The script therefore fetches via
`wget -c` subprocess (resumable — the big BOC list pages often need
several resumes to complete), validates every download (HTML must
contain the meetings table and close with `</html>`; PDFs must parse
with pypdf), retries up to 15 times, and caches by URL hash. If you
rerun elsewhere and plain HTTP works, the wget path still works.

## Setup

```bash
cd ~/workspace/gwinnett-rezoning-tracker
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
```

## Run

```bash
# 48-month pull (2022-11-25 .. 2026-11-25)
.venv/bin/python gwinnett_rez_tracker.py --since 2022-11-25 --until 2026-11-25

# List meetings only, download nothing
.venv/bin/python gwinnett_rez_tracker.py --since 2022-11-25 --until 2026-11-25 --dry-run

# Validate the 2026-05-25..2026-11-25 subset against the hand-verified CSV
.venv/bin/python gwinnett_rez_tracker.py --since 2026-05-25 --until 2026-11-25 --validate
```

Re-runs reuse `cache/`, so only new/changed PDFs are downloaded.

## Outputs (`output/`)

- `Gwinnett_Rezoning_<since>_<until>.csv` — appearances, columns:
  Date, Body, Item Number, Case Number, Title, Action Taken,
  Agenda Link, Minutes Link, Multifamily/Attached Screen
  (same columns as the verified 6-month file in `~/workspace/your_files/`).
- `..._distinct_cases.csv` — one row per case: first/last seen,
  appearances, status (Approved/Denied/Withdrawn/Pending), BOC final
  date + action.
- `run_report.json` — meetings by body/year, zero-item meetings,
  unofficial-minutes meetings, download/parse failures, SUP counts,
  case-number formats found, and per-year REZ sequence gaps.
  Missing sequence numbers are reported, never invented.

## Multifamily/Attached Screen

Simple keyword screen on the title text (documented in the script):
townhouse, apartment, condo, multifamily, mixed-residential,
independent/assisted/senior living, retirement community, R-TH, R-IF,
LRR, MRR, duplex/triplex/quadplex, stacked, RM district. UDOA cases are
labeled "Text amendment". It is a screen, not a legal determination —
verify product in the staff packet before relying on it.

## Caveats

- PC recommendations in minutes can conflict with the PC recommendation
  as recorded in BOC minutes (known example: REZ2026-00022/-00023,
  June 2026). BOC final actions are the authoritative outcome.
- Minutes marked "Unofficial" are flagged in the Action Taken column
  and in `run_report.json`.
- Cases whose BOC final action predates the window appear only if they
  also appeared inside the window.
- Rows flagged "agenda only - no minutes action parsed" (36 in the
  48-month run) are mostly "ADMINISTRATIVELY HELD" list mentions and a
  few items with no `{Action:}` block in the minutes (e.g.
  REZ2026-00038 at PC 2026-09-01, listed with Department
  Recommendation: DENIAL but no recorded PC action, and no BOC
  appearance in the window).
- Validation vs the hand-verified 6-month CSV (2026-05-25..2026-11-25):
  all 52 verified rows reconcile on case + outcome. The script adds 3
  PC appearances the earlier pull missed — CIC2026-00007, CIC2026-00008,
  and REZ2026-00038 at PC 2026-09-01 (New Business F.1-F.3 in the
  official minutes) — and REZ2026-00022/-00023 actions match the
  BOC-recorded PC recommendations noted in the verified file.
