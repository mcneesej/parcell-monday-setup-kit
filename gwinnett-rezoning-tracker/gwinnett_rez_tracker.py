#!/usr/bin/env python3
"""
Gwinnett County, GA — Rezoning Tracker (unincorporated county only)

Deterministic pull of rezoning-related agenda items from official
gwinnettcounty.com meeting lists, agendas, and minutes. Patterned on the
Marietta multifamily tracker (enumerate meetings first, no keyword search).

Bodies:
  - Planning Commission (board 24): Regular + Special meetings, 7pm
    (recommendation body)
  - Board of Commissioners (board 52): "Public Hearing" meetings ONLY
    (final decision body). Work/Business/Executive/Informal/Special/
    Invocation sessions are excluded.

Included case types (as printed in the PDFs):
  REZ####-#####, CIC####-##### (Change in Conditions), UDOA####-#####
  (UDO text amendments). Older/other printed formats (e.g. RZ-YY-NNN)
  are captured if present and reported in run_report.json.
Excluded: standalone SUP, TSP, variances, plats, contracts,
  proclamations (SUPs are counted per meeting in the run report).

Fetch note: from some networks, python-requests/curl responses from
gwinnettcounty.com arrive truncated/corrupted; `wget` delivers complete
files. This script therefore fetches with wget (subprocess), validates
every download (HTML must contain the meetings table; PDFs must parse
with pypdf), retries up to 4 times, and caches everything under cache/.

Outputs (output/):
  Gwinnett_Rezoning_<since>_<until>.csv              one row per appearance
  Gwinnett_Rezoning_<since>_<until>_distinct_cases.csv  one row per case
  run_report.json                                    meetings, failures,
                                                     zero-item meetings,
                                                     unofficial minutes,
                                                     case-number gaps

Usage:
  .venv/bin/python gwinnett_rez_tracker.py --since 2022-11-25 --until 2026-11-25
  .venv/bin/python gwinnett_rez_tracker.py --dry-run   # list meetings only
  .venv/bin/python gwinnett_rez_tracker.py --validate  # check 2026 6-mo subset
                                                       # vs the verified CSV

Requires: beautifulsoup4, pypdf (see requirements.txt) + wget on PATH.
Be polite: sequential requests with a sleep between downloads.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import re
import subprocess
import sys
import time
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from urllib.parse import urljoin

from bs4 import BeautifulSoup
from pypdf import PdfReader

BASE = "https://www.gwinnettcounty.com"
LIST_URL = (BASE + "/government/departments/county-clerk/boards-authorities"
            "/-/bacs/meetings/{board}/{year}")
BOARDS = {
    "Planning Commission": 24,
    "Board of Commissioners Public Hearing": 52,
}
PC_BODY = "Planning Commission"
BOC_BODY = "Board of Commissioners Public Hearing"

# Case-number formats as printed. Primary: REZ2026-00029. The alternates
# catch older styles if they appear in 2022-2023 PDFs; every distinct
# format actually found is reported in run_report.json.
# no leading \b: BOC minutes print e.g. "AmendmentUDOA2026-00001" glued to
# the preceding word. Prefix+year+dash+digits is specific enough.
CASE_RE = re.compile(
    r"(REZ|CIC|UDOA|SUP|TSP|RZC|RZM|RZR|RZ)[-\s]?(\d{4}|\d{2})-(\d{3,5})\b")
# PDF text extraction sometimes splits the year: "REZ20 26-00025"
SPLIT_CASE_RE = re.compile(r"\b(REZ|CIC|UDOA|SUP|TSP|RZC|RZM|RZR|RZ)(\d{2})\s+(\d{2})-")
SECTION_END_RE = re.compile(
    r"\b[A-Z]\s*\.\s*(Audience Comments|Adjournment|Committee Reports|"
    r"Comments by Staff|Announcements|Approval of Minutes)")
# Gwinnett rezoning case prefixes by era: RZC/RZM/RZR (through 2024) ->
# REZ (2025-). All are map rezonings ("Rezoning of Tax Parcel ...").
INCLUDED_PREFIXES = {"REZ", "CIC", "UDOA", "RZC", "RZM", "RZR", "RZ"}
GCID_RE = re.compile(r"\b(20\d{2}-\d{4})\b")
ACTION_RE = re.compile(r"\{Action:\s*(.*?)\}", re.S)
VOTE_RE = re.compile(r"Vote:\s*(\d+)\s*-\s*(\d+)(?:\s*-\s*(\d+))?")

MF_KEYWORDS = [
    ("townhouse", "Attached - townhouses"),
    ("apartment", "Multifamily - apartments"),
    ("condo", "Multifamily - condos"),
    ("multifamily", "Multifamily"),
    ("multi-family", "Multifamily"),
    ("mixed-residential", "Multifamily/mixed-residential"),
    ("mixed residential", "Multifamily/mixed-residential"),
    ("independent living", "Multifamily - independent living"),
    ("assisted living", "Multifamily - assisted living"),
    ("senior living", "Multifamily - senior living"),
    ("retirement community", "Multifamily - retirement community"),
    ("r-th", "Attached - R-TH"),
    ("r-if", "Attached/mixed - R-IF"),
    ("lrr", "Multifamily - LRR"),
    ("mrr", "Multifamily - MRR"),
    ("duplex", "Attached - duplex"),
    ("triplex", "Attached - triplex"),
    ("quadplex", "Attached - quadplex"),
    ("stacked", "Attached - stacked"),
]


def mf_screen(title: str, case_no: str) -> str:
    if case_no.startswith("UDOA"):
        return "Text amendment"
    t = title.lower()
    for kw, label in MF_KEYWORDS:
        if kw in t:
            return label + (" (CIC, not map change)" if case_no.startswith("CIC") else "")
    # RM district requested (e.g. "to RM" / "RM-12") — check zoning-change text
    if re.search(r"\bto\s+rm\b|\brm-\d", t):
        return "Multifamily - RM district"
    return "No"


def clean(s: str) -> str:
    return " ".join((s or "").split())


# --- Fetch (wget + validation + cache) ---------------------------------------
class Fetcher:
    def __init__(self, cache_dir: Path, delay: float = 0.6):
        self.cache_dir = cache_dir
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.delay = delay
        self.failures: list[dict] = []

    def _wget(self, url: str, dest: Path) -> bool:
        try:
            r = subprocess.run(
                ["wget", "-q", "-c", "--timeout=30", "--tries=1",
                 "--user-agent=Mozilla/5.0 (compatible; GwinnettRezTracker/1.0)",
                 "-O", str(dest), url],
                timeout=90, capture_output=True)
            return r.returncode == 0 and dest.exists() and dest.stat().st_size > 0
        except Exception:
            return False

    def get(self, url: str, *, binary: bool, validate=None):
        """Return bytes (binary) or str. validate(data)->bool gates caching."""
        key = hashlib.sha256(url.encode()).hexdigest()[:20]
        suffix = ".pdf" if binary else ".html"
        cached = self.cache_dir / f"{key}{suffix}"
        if cached.exists():
            data = cached.read_bytes() if binary else cached.read_text(
                encoding="utf-8", errors="replace")
            if validate is None or validate(data):
                return data
            cached.unlink()  # stale/corrupt cache entry — refetch
        tmp = self.cache_dir / f".tmp_{key}{suffix}"
        for attempt in range(15):
            if self._wget(url, tmp):
                data = tmp.read_bytes() if binary else tmp.read_text(
                    encoding="utf-8", errors="replace")
                if validate is None or validate(data):
                    tmp.replace(cached)
                    time.sleep(self.delay)
                    return data
            time.sleep(2 * (attempt + 1))
        self.failures.append({"url": url, "kind": "pdf" if binary else "html"})
        return None


def html_ok(data: str) -> bool:
    return "Meeting Date/Time" in data and "</html>" in data.lower()


def pdf_ok(data: bytes) -> bool:
    if not data.startswith(b"%PDF"):
        return False
    try:
        r = PdfReader(io.BytesIO(data))
        return len(r.pages) > 0
    except Exception:
        return False


def pdf_text(data: bytes) -> str:
    try:
        reader = PdfReader(io.BytesIO(data))
    except Exception:
        return ""
    parts = []
    for page in reader.pages:
        try:
            parts.append(page.extract_text() or "")
        except Exception:
            parts.append("")
    return "\n".join(parts)


# --- Step 1: enumerate meetings ----------------------------------------------
@dataclass
class Meeting:
    body: str
    meeting_date: str
    meeting_type: str
    agenda_url: str | None = None
    package_url: str | None = None
    minutes_url: str | None = None
    unofficial_minutes: bool = False


def list_meetings(fetcher: Fetcher, body: str, board: int, year: int) -> list[Meeting]:
    url = LIST_URL.format(board=board, year=year)
    html = fetcher.get(url, binary=False, validate=html_ok)
    if not html:
        print(f"  ! list page failed: {url}", file=sys.stderr)
        return []
    soup = BeautifulSoup(html, "html.parser")
    table = soup.find("table")
    if not table:
        return []
    out = []
    for tr in table.find_all("tr")[1:]:
        cells = tr.find_all(["td", "th"])
        if len(cells) < 2:
            continue
        date_txt = cells[0].get_text(" ", strip=True)
        m = re.match(r"(\d{2})/(\d{2})/(\d{4})", date_txt)
        if not m:
            continue
        d = date(int(m.group(3)), int(m.group(1)), int(m.group(2)))
        mtype = cells[1].get_text(" ", strip=True)
        def cell_link(idx):
            if idx >= len(cells):
                return None
            a = cells[idx].find("a", href=True)
            if not a:
                return None
            href = a["href"]
            if href.endswith("/notice/") or "/notice/" in href:
                return None
            return urljoin(BASE, href)
        # columns: 0 Date, 1 Meeting, 2 Notice, 3 Agenda, 4 Package, 5 Minutes, 6 Video
        mtg = Meeting(body=body, meeting_date=d.isoformat(), meeting_type=mtype,
                      agenda_url=cell_link(3), package_url=cell_link(4),
                      minutes_url=cell_link(5))
        if mtg.minutes_url and "Unofficial" in mtg.minutes_url:
            mtg.unofficial_minutes = True
        out.append(mtg)
    return out


# --- Step 2: parse items from one meeting's texts ----------------------------
@dataclass
class Appearance:
    date: str
    body: str
    item_number: str
    case_number: str
    title: str
    action: str
    agenda_link: str
    minutes_link: str
    screen: str


def find_segments(text: str, body: str) -> dict[str, dict]:
    """Return {case_no: {segment, item_number, action_raw}} anchored on
    item-like mentions: GCID+case (BOC) or 'Case Number: case' (PC),
    falling back to the first mention."""
    text = SPLIT_CASE_RE.sub(r"\1\2\3-", text)
    anchors: dict[str, int] = {}
    formats: set[str] = set()
    mentions = list(CASE_RE.finditer(text))
    for m in mentions:
        case = f"{m.group(1)}{m.group(2)}-{m.group(3)}"
        formats.add(f"{m.group(1)}<{'YYYY' if len(m.group(2))==4 else 'YY'}>-<{len(m.group(3))} digits>")
        if case in anchors:
            continue
        before = text[max(0, m.start() - 60):m.start()]
        if body == BOC_BODY and GCID_RE.search(before):
            anchors[case] = m.start()
        elif "Case Number" in before or "Case Number:" in before:
            anchors[case] = m.start()
    for m in mentions:  # fallback: first mention of any case not anchored
        case = f"{m.group(1)}{m.group(2)}-{m.group(3)}"
        anchors.setdefault(case, m.start())
    # segment end = next anchor of a DIFFERENT included/excluded case
    ordered = sorted(anchors.items(), key=lambda kv: kv[1])
    out: dict[str, dict] = {}
    for i, (case, start) in enumerate(ordered):
        end = ordered[i + 1][1] if i + 1 < len(ordered) else start + 3500
        seg = text[start:min(end, start + 3500)]
        # don't let a trailing section (e.g. Adjournment's {Action:}) bleed in
        sec = SECTION_END_RE.search(seg, 80)
        if sec:
            seg = seg[:sec.start()]
        # item number
        item_no = ""
        if body == BOC_BODY:
            g = GCID_RE.search(text[max(0, start - 60):start])
            item_no = g.group(1) if g else ""
        else:
            pre = text[max(0, start - 600):start]
            num = re.search(r"(\d+)\s*\.\s*Case Number\s*:?\s*$", pre)
            wide = text[max(0, start - 6000):start]
            letter = None
            for lm in re.finditer(r"\b([A-Z])\s*\.\s*(Old Business|New Business|Public Hearing)", wide):
                letter = lm.group(1)
            if num and letter:
                item_no = f"{letter}.{num.group(1)}"
            elif num:
                item_no = num.group(1)
        out[case] = {"segment": seg, "item_number": item_no, "formats": formats}
    return out


def extract_title(segment: str) -> str:
    seg = segment
    seg = ACTION_RE.split(seg)[0] if "{Action:" in seg else seg
    seg = re.sub(r"^\s*Case Number\s*:?\s*\S+\s*", "", seg)
    seg = clean(seg)
    # cut trailing recommendation boilerplate where it starts
    for marker in ("[Planning Department Recommendation", "[Department Recommendation",
                   "Department Recommendation:"):
        if marker in seg:
            seg = seg.split(marker)[0].strip(" ;[")
            break
    return seg[:600]


def extract_action(segment: str) -> str:
    m = ACTION_RE.search(segment)
    if m:
        raw = clean(m.group(1))
        # keep through the vote tally, drop the roll-call name list
        v = VOTE_RE.search(raw)
        if v:
            raw = raw[:v.end()]
        # drop roll-call list only ("Name-Yes; Name-No; ..."), never the
        # motion maker ("Motion: Archer Second: ...")
        raw = re.sub(r";?\s*(Harkness|Hendrickson|Carden|Ku|Watkins|Holtkamp|Nicolosi|"
                     r"Crotser|Farver|Archer|Withrow|Brockway|Franklin|Fellows)"
                     r"\s*-\s*(Yes|No|Absent|Abstained).*$", "", raw)
        return clean(raw)[:220]
    low = segment.lower()
    if "administratively withdrawn" in low:
        return "Administratively Withdrawn"
    if "withdrawn by applicant" in low or "(withdrawn" in low:
        return "Withdrawn by applicant"
    if "withdrawn" in low[:200]:
        return "Withdrawn"
    return ""


def parse_meeting(mtg: Meeting, agenda_text: str, minutes_text: str):
    """Merge agenda + minutes segments; minutes win for action/title."""
    formats: set[str] = set()
    sup_cases: set[str] = set()
    merged: dict[str, dict] = {}
    for src_text, is_minutes in ((agenda_text, False), (minutes_text, True)):
        if not src_text:
            continue
        segs = find_segments(src_text, mtg.body)
        for case, info in segs.items():
            formats |= info["formats"]
            if case.startswith("SUP"):
                sup_cases.add(case)
                continue
            if not any(case.startswith(p) for p in INCLUDED_PREFIXES):
                continue
            cur = merged.setdefault(case, {"title": "", "action": "", "item_number": ""})
            title = extract_title(info["segment"])
            if title and (is_minutes or not cur["title"] or len(title) > len(cur["title"])):
                cur["title"] = title
            if info["item_number"] and not cur["item_number"]:
                cur["item_number"] = info["item_number"]
            if is_minutes:
                act = extract_action(info["segment"])
                if act:
                    cur["action"] = act
    rows = []
    for case in sorted(merged):
        info = merged[case]
        action = info["action"]
        if not action:
            # withdrawn markers sometimes live only in the agenda segment
            action = "agenda only - no minutes action parsed"
        if mtg.unofficial_minutes and action != "agenda only - no minutes action parsed":
            action += " (Unofficial minutes)"
        rows.append(Appearance(
            date=mtg.meeting_date, body=mtg.body,
            item_number=info["item_number"], case_number=case,
            title=info["title"], action=action,
            agenda_link=mtg.agenda_url or "", minutes_link=mtg.minutes_url or "",
            screen=mf_screen(info["title"], case)))
    return rows, formats, sup_cases


# --- Main ----------------------------------------------------------------------
def main() -> int:
    ap = argparse.ArgumentParser(description="Gwinnett County rezoning tracker")
    ap.add_argument("--since", default="2022-11-25")
    ap.add_argument("--until", default="2026-11-25")
    ap.add_argument("--outdir", default="output")
    ap.add_argument("--cache", default="cache")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--validate", action="store_true",
                    help="compare 2026-05-25..2026-11-25 subset vs verified CSV")
    ap.add_argument("--verified-csv",
                    default=str(Path.home() / "workspace/your_files/Gwinnett_Rezoning_2026-05-25_2026-11-25.csv"))
    args = ap.parse_args()

    since, until = date.fromisoformat(args.since), date.fromisoformat(args.until)
    outdir, cache = Path(args.outdir), Path(args.cache)
    outdir.mkdir(parents=True, exist_ok=True)
    fetcher = Fetcher(cache)

    meetings: list[Meeting] = []
    for body, board in BOARDS.items():
        for year in range(since.year, until.year + 1):
            ms = list_meetings(fetcher, body, board, year)
            print(f"{body} {year}: {len(ms)} rows listed")
            for m in ms:
                if not (since.isoformat() <= m.meeting_date <= until.isoformat()):
                    continue
                if "cancel" in m.meeting_type.lower():
                    continue
                if body == BOC_BODY and m.meeting_type.strip() != "Public Hearing":
                    continue
                if body == PC_BODY and not re.search(r"Regular Meeting|Special Meeting", m.meeting_type):
                    continue
                meetings.append(m)
    # dedupe identical body+date (same meeting can appear on two year pages
    # only if the site mislabels; keep first)
    seen, uniq = set(), []
    for m in sorted(meetings, key=lambda x: (x.meeting_date, x.body)):
        k = (m.body, m.meeting_date, m.agenda_url or m.minutes_url or "")
        if k in seen:
            continue
        seen.add(k); uniq.append(m)
    meetings = uniq
    by_body_year = Counter((m.body, m.meeting_date[:4]) for m in meetings)
    print(f"\n{len(meetings)} meetings in window {since} .. {until}")
    for k in sorted(by_body_year):
        print(f"  {k[0]} {k[1]}: {by_body_year[k]}")
    if args.dry_run:
        for m in meetings:
            print(f"  {m.meeting_date} {m.body} [{m.meeting_type}] agenda={bool(m.agenda_url)} minutes={bool(m.minutes_url)}")
        return 0

    all_rows: list[Appearance] = []
    formats_found: set[str] = set()
    zero_meetings, sup_counts = [], {}
    unofficial = []
    parse_failures = []
    for mtg in meetings:
        if mtg.unofficial_minutes:
            unofficial.append(f"{mtg.meeting_date} {mtg.body}")
        agenda_text = minutes_text = ""
        if mtg.agenda_url:
            data = fetcher.get(mtg.agenda_url, binary=True, validate=pdf_ok)
            agenda_text = pdf_text(data) if data else ""
            if not agenda_text:
                parse_failures.append({"date": mtg.meeting_date, "body": mtg.body,
                                       "doc": "agenda", "url": mtg.agenda_url})
        if mtg.minutes_url:
            data = fetcher.get(mtg.minutes_url, binary=True, validate=pdf_ok)
            minutes_text = pdf_text(data) if data else ""
            if not minutes_text:
                parse_failures.append({"date": mtg.meeting_date, "body": mtg.body,
                                       "doc": "minutes", "url": mtg.minutes_url})
        rows, fmts, sups = parse_meeting(mtg, agenda_text, minutes_text)
        formats_found |= fmts
        sup_counts[f"{mtg.meeting_date}|{mtg.body}"] = len(sups)
        if not rows:
            zero_meetings.append(f"{mtg.meeting_date} {mtg.body} [{mtg.meeting_type}]")
        print(f"{mtg.meeting_date} {mtg.body}: {len(rows)} included, {len(sups)} SUP excluded")
        all_rows += rows

    # dedupe same case+date+body
    dedup: dict[tuple, Appearance] = {}
    for r in all_rows:
        dedup.setdefault((r.date, r.body, r.case_number), r)
    rows = sorted(dedup.values(), key=lambda r: (r.date, r.body, r.case_number))

    main_name = f"Gwinnett_Rezoning_{args.since}_{args.until}.csv"
    fields = ["Date", "Body", "Item Number", "Case Number", "Title",
              "Action Taken", "Agenda Link", "Minutes Link",
              "Multifamily/Attached Screen"]
    with (outdir / main_name).open("w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh); w.writerow(fields)
        for r in rows:
            w.writerow([r.date, r.body, r.item_number, r.case_number, r.title,
                        r.action, r.agenda_link, r.minutes_link, r.screen])

    # distinct-case summary
    by_case: dict[str, list[Appearance]] = defaultdict(list)
    for r in rows:
        by_case[r.case_number].append(r)
    distinct_rows = []
    for case in sorted(by_case):
        apps = sorted(by_case[case], key=lambda r: r.date)
        boc_finals = [a for a in apps if a.body == BOC_BODY and
                      re.search(r"approved|denied", a.action, re.I)]
        final = boc_finals[-1] if boc_finals else None
        if final:
            status = "Approved" if re.search(r"approved", final.action, re.I) else "Denied"
            final_txt, final_date = final.action, final.date
        elif any("withdrawn" in a.action.lower() for a in apps):
            status, final_txt, final_date = "Withdrawn", "", ""
        else:
            status, final_txt, final_date = "Pending (no BOC final in window)", "", ""
        distinct_rows.append([case, apps[0].date, apps[-1].date, len(apps),
                              status, final_date, final_txt,
                              apps[-1].title, apps[-1].screen])
    with (outdir / f"Gwinnett_Rezoning_{args.since}_{args.until}_distinct_cases.csv").open(
            "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["Case Number", "First Seen", "Last Seen", "Appearances",
                    "Status (as of until)", "BOC Final Date", "BOC Final Action",
                    "Title (latest appearance)", "Multifamily/Attached Screen"])
        w.writerows(distinct_rows)

    # per-year sequence gaps for every rezoning prefix (numeric suffix).
    # NOTE: RZC/RZM/RZR appear to share ONE numbering sequence per year
    # (e.g. RZC2023-00005 and RZM2023-00005 are different cases), so gaps
    # are reported per prefix as printed, never merged or invented.
    gaps = {}
    for prefix in ("REZ", "RZC", "RZM", "RZR", "CIC"):
        for year in range(since.year, until.year + 1):
            nums = sorted({int(c.split("-")[1]) for c in by_case
                           if c.startswith(f"{prefix}{year}-")})
            if nums:
                missing = [n for n in range(1, max(nums) + 1) if n not in nums]
                gaps[f"{prefix}{year}"] = {
                    "found_count": len(nums), "max": max(nums),
                    "missing_in_sequence": [f"{prefix}{year}-{n:05d}" for n in missing]}
    report = {
        "window": [args.since, args.until],
        "meetings_by_body_year": {f"{k[0]} {k[1]}": v for k, v in sorted(by_body_year.items())},
        "meetings_total": len(meetings),
        "appearance_rows": len(rows),
        "distinct_cases": len(by_case),
        "distinct_by_prefix": dict(Counter(re.match(r"[A-Z]+", c).group(0) for c in by_case)),
        "case_formats_found": sorted(formats_found),
        "zero_item_meetings": zero_meetings,
        "unofficial_minutes_meetings": unofficial,
        "download_failures": fetcher.failures,
        "parse_failures": parse_failures,
        "sup_excluded_per_meeting": sup_counts,
        "rez_sequence_gaps_by_year": gaps,
        "boc_final_outcomes": dict(Counter(r[4] for r in distinct_rows)),
    }
    (outdir / "run_report.json").write_text(json.dumps(report, indent=2), encoding="utf-8")

    print(f"\nAppearances: {len(rows)}  Distinct cases: {len(by_case)}")
    print(f"By prefix: {report['distinct_by_prefix']}")
    print(f"BOC final outcomes: {report['boc_final_outcomes']}")
    print(f"Zero-item meetings: {len(zero_meetings)}  Download failures: {len(fetcher.failures)}  Parse failures: {len(parse_failures)}")
    print(f"Outputs in {outdir}/")

    if args.validate:
        validate(rows, Path(args.verified_csv))
    return 0


def validate(rows: list[Appearance], verified_csv: Path) -> None:
    print("\n=== VALIDATION vs verified 6-month CSV ===")
    if not verified_csv.exists():
        print(f"! verified CSV not found: {verified_csv}")
        return
    mine = {(r.date, r.body, r.case_number): r for r in rows
            if "2026-05-25" <= r.date <= "2026-11-25"}
    theirs = {}
    with verified_csv.open(encoding="utf-8") as fh:
        for row in csv.DictReader(fh):
            theirs[(row["Date"], row["Body"], row["Case Number"])] = row
    print(f"verified rows: {len(theirs)}  mine in subset: {len(mine)}")
    missing = sorted(set(theirs) - set(mine))
    extra = sorted(set(mine) - set(theirs))
    for k in missing:
        print(f"  MISSING in mine: {k}  verified action: {theirs[k]['Action Taken']}")
    for k in extra:
        print(f"  EXTRA in mine:   {k}  my action: {mine[k].action}")
    def outcome(txt):
        t = txt.lower()
        for w in ("denied without prejudice", "denied", "approved", "approval",
                  "tabled", "withdrawn"):
            if w in t:
                return w
        return t[:30]
    mism = 0
    for k in sorted(set(theirs) & set(mine)):
        a, b = outcome(theirs[k]["Action Taken"]), outcome(mine[k].action)
        # approval vs approved wording differs PC/BOC — treat as same family
        fam = lambda x: "approv" if x.startswith("approv") else x
        if fam(a) != fam(b):
            mism += 1
            print(f"  ACTION MISMATCH {k}: verified={theirs[k]['Action Taken']!r} mine={mine[k].action!r}")
    print(f"action mismatches: {mism}")
    # ground-truth spot checks
    checks = [
        (("2026-07-28", BOC_BODY, "REZ2026-00029"), "denied", "2026-0998"),
        (("2026-07-28", BOC_BODY, "REZ2026-00030"), "denied", "2026-0999"),
        (("2026-07-28", BOC_BODY, "REZ2026-00027"), "approved", "2026-0997"),
    ]
    for key, want, gcid in checks:
        r = mine.get(key)
        ok = bool(r) and want in r.action.lower() and r.item_number == gcid
        print(f"  spot {key}: {'PASS' if ok else 'FAIL'} -> {r.action if r else 'NOT FOUND'} item={r.item_number if r else ''}")
    bad31 = ("2026-09-22", BOC_BODY, "REZ2026-00031") in mine
    print(f"  spot REZ2026-00031 absent 2026-09-22: {'PASS' if not bad31 else 'FAIL'}")
    for c in ("REZ2026-00024", "REZ2026-00037", "REZ2026-00038"):
        present = any(k[2] == c for k in mine)
        print(f"  spot {c} absent in 2026 subset: {'PASS' if not present else 'FAIL'}")


if __name__ == "__main__":
    raise SystemExit(main())
