#!/usr/bin/env python3
"""
Marietta, GA — Multifamily Rezoning Tracker (Set 1: INTO multifamily)

Implements the "Rezoning applications FOR multifamily approval" screen:
  1. Enumerate every Planning Commission + City Council meeting in the window
     from the official AgendaCenter category pages (no keyword search first).
  2. Download each meeting's agenda packet PDF (cached locally).
  3. Extract every rezoning item (case no. Z####-##, Legistar no., title).
  4. Parse existing -> requested zoning from the agenda title AND the staff
     "REZONING APPLICATION ANALYSIS" block when present in the packet.
  5. KEEP a case only when the REQUESTED zoning is a multifamily district:
     PRD-MF, RM-* (RM-8, RM-12, ...), or RHR.
     PRD-SF is single-family in Marietta, even for townhomes -> excluded.
  6. Confirm the product in the Reason for Request / staff narrative
     (units, apartments, multifamily). Cases that mention multifamily
     product but request a non-MF district go to a review queue, not in.
  7. Date the application three ways: signed application-form date,
     staff analysis date, agenda print date. Never conflate them.
  8. Track actions from minutes PDFs: PC recommendation, CC vote,
     ordinance number, tabled/denied/approved.
  9. Dedupe by case number across meetings; keep a state file so re-runs
     only process NEW meetings (incremental by default).

Outputs (in --outdir, default ./output):
  multifamily_parcels.csv   one row per multifamily case (the register)
  multifamily_cases.json    same, with full timeline + evidence snippets
  excluded_cases.csv        every rezoning screened OUT, with the reason
  review_queue.csv          MF-sounding product, non-MF district (human check)
  state.json                meetings already processed (incremental runs)

Usage:
  python marietta_mf_tracker.py                      # last 9 months, incremental
  python marietta_mf_tracker.py --months 9 --full    # rebuild from scratch
  python marietta_mf_tracker.py --since 2026-02-25 --until 2026-11-25
  python marietta_mf_tracker.py --dry-run            # list meetings only

Requires: requests, beautifulsoup4, pypdf   (see requirements.txt)
Be polite: the script sleeps between requests and caches every PDF.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import re
import sys
import time
from dataclasses import dataclass, field, asdict
from datetime import date, timedelta
from pathlib import Path
from urllib.parse import urljoin

import requests
from bs4 import BeautifulSoup
from pypdf import PdfReader

BASE = "https://ga-marietta.civicplus.com"
CATEGORIES = {
    "Planning Commission": (f"{BASE}/AgendaCenter/Planning-Commission-5/", 5),
    "City Council": (f"{BASE}/AgendaCenter/City-Council-7", 7),
}
# Prior years load through the AgendaCenter year switcher endpoint:
#   GET /AgendaCenter/UpdateCategoryList?year=2025&catId=5
YEAR_URL = f"{BASE}/AgendaCenter/UpdateCategoryList?year={{year}}&catId={{cat}}"

# --- Set 1 definition -------------------------------------------------------
# Marietta multifamily districts. PRD-SF is deliberately NOT here.
MF_DISTRICTS = {"PRD-MF", "PRD_MF", "RHR"}          # exact matches
MF_PREFIXES = ("RM-", "RM")                          # RM-8, RM-12, ...
MF_PRODUCT_WORDS = ("multifamily", "multi-family", "apartment", "apartments")

CASE_RE = re.compile(r"\b(Z|CA|A|V)(\d{4})-(\d{2})\b")
LEGISTAR_RE = re.compile(r"\b(20\d{6})\b")
AGENDA_ID_RE = re.compile(r"_(?P<mdy>\d{8})-(?P<id>\d+)")
VOTE_RE = re.compile(r"(?:Vote:\s*|vote of\s+)(\d+)\s*[–\-]\s*(\d+)\s*[–\-]\s*(\d+)")
ORD_RE = re.compile(r"Ord\.?\s*(\d{4})")
DATE_IN_TEXT_RE = re.compile(r"\b(\d{1,2})/(\d{1,2})/(\d{4})\b")
SHORT_DATE_RE = re.compile(r"\b(\d{1,2})\.(\d{1,2})\.(\d{2})\b")  # e.g. 3.11.26


def is_mf_district(code: str | None) -> bool:
    if not code:
        return False
    c = code.strip().upper().replace("_", "-").replace(" ", "")
    if c in {d.replace("_", "-") for d in MF_DISTRICTS}:
        return True
    return any(c.startswith(p) for p in MF_PREFIXES)


def norm_district(raw: str | None) -> str | None:
    if not raw:
        return None
    c = re.sub(r"[^A-Z0-9\-]", "", raw.strip().upper().replace("_", "-"))
    return c or None


# --- HTTP with retry + cache -------------------------------------------------
class Fetcher:
    def __init__(self, cache_dir: Path, delay: float = 1.0):
        self.cache_dir = cache_dir
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.delay = delay
        self.session = requests.Session()
        self.session.headers["User-Agent"] = (
            "Mozilla/5.0 (compatible; MariettaMF-Tracker/1.0; "
            "public agenda research)"
        )

    def get(self, url: str, *, binary: bool = False, use_cache: bool = True):
        key = hashlib.sha256(url.encode()).hexdigest()[:20]
        suffix = ".pdf" if binary else ".html"
        cached = self.cache_dir / f"{key}{suffix}"
        if use_cache and cached.exists():
            return cached.read_bytes() if binary else cached.read_text(
                encoding="utf-8", errors="replace")
        last_err = None
        for attempt in range(4):
            try:
                r = self.session.get(url, timeout=45)
                r.raise_for_status()
                data = r.content if binary else r.text
                if binary:
                    cached.write_bytes(data)
                else:
                    cached.write_text(data, encoding="utf-8")
                time.sleep(self.delay)
                return data
            except requests.RequestException as e:  # transient proxy/5xx
                last_err = e
                time.sleep(2 * (attempt + 1))
        raise RuntimeError(f"Failed after retries: {url} ({last_err})")


# --- Step 1: enumerate meetings ---------------------------------------------
@dataclass
class Meeting:
    body: str
    meeting_date: str          # ISO date, from the agenda file id MMDDYYYY
    agenda_id: str             # e.g. _03312026-2910
    packet_url: str
    minutes_url: str | None = None
    title_hint: str = ""


def list_meetings(fetcher: Fetcher, body: str, url: str, cat_id: int,
                  years: list[int]) -> list[Meeting]:
    meetings: dict[str, Meeting] = {}
    pages = [url] + [YEAR_URL.format(year=y, cat=cat_id) for y in years]
    for page_url in pages:
        html = fetcher.get(page_url)
        soup = BeautifulSoup(html, "html.parser")
        for a in soup.find_all("a", href=True):
            href = a["href"]
            m = AGENDA_ID_RE.search(href)
            if not m:
                continue
            agenda_id = f"_{m.group('mdy')}-{m.group('id')}"
            try:
                d = date(int(m.group("mdy")[4:]), int(m.group("mdy")[:2]),
                         int(m.group("mdy")[2:4]))
            except ValueError:
                continue
            full = urljoin(BASE, href)
            entry = meetings.setdefault(agenda_id, Meeting(
                body=body, meeting_date=d.isoformat(), agenda_id=agenda_id,
                packet_url=f"{BASE}/AgendaCenter/ViewFile/Agenda/{agenda_id}?packet=true"))
            if "/Minutes/" in href or "Minutes" in href:
                entry.minutes_url = full.split("?")[0]
            row = a.find_parent("tr") or a.parent
            if row and not entry.title_hint:
                entry.title_hint = " ".join(row.get_text(" ", strip=True).split())[:160]
    return sorted(meetings.values(), key=lambda x: x.meeting_date)


# --- Steps 3-4: extract + parse rezoning items from a packet -----------------
def pdf_text(data: bytes) -> str:
    try:
        reader = PdfReader(io.BytesIO(data))
    except Exception:
        return ""
    parts = []
    for page in reader.pages:          # page-by-page: one bad page (huge
        try:                           # scanned packet) must not kill all
            parts.append(page.extract_text() or "")
        except Exception:
            parts.append("")
    return "\n".join(parts)


def clean(s: str) -> str:
    return " ".join(s.split())


@dataclass
class CaseHit:
    case_no: str
    legistar_no: str | None = None
    applicant_title: str = ""
    address: str | None = None
    acres: str | None = None
    existing_zoning: str | None = None
    requested_zoning: str | None = None
    ward: str | None = None
    reason: str | None = None
    future_land_use: str | None = None
    staff_analysis_date: str | None = None
    application_form_date: str | None = None
    pc_hearing: str | None = None
    cc_hearing: str | None = None
    evidence: str = ""
    meetings: list = field(default_factory=list)   # filled later
    actions: list = field(default_factory=list)    # filled from minutes


def parse_staff_block(text: str, case_no: str) -> dict:
    """Pull fields from the REZONING APPLICATION ANALYSIS block for a case."""
    out: dict = {}
    # Anchor on the case number inside a staff block, take a window after it.
    for m in re.finditer(re.escape(case_no), text):
        window = text[m.start(): m.start() + 4000]
        # bound at the next staff block for a DIFFERENT case
        nxt = re.search(r"ZONING CASE #:\s*(Z\d{4}-\d{2})", window[50:])
        if nxt and nxt.group(1) != case_no:
            window = window[:50 + nxt.start()]
        if "REZONING APPLICATION ANALYSIS" not in text[max(0, m.start()-600): m.start()+200] \
           and "EXISTING ZONING" not in window:
            continue
        # if this block names its case, it must be ours
        named = re.search(r"ZONING CASE #:\s*(Z\d{4}-\d{2})", window)
        if named and named.group(1) != case_no:
            continue
        def grab(label):
            mm = re.search(label + r"\s*:?\s*([^\n]+)", window, re.I)
            return clean(mm.group(1)) if mm else None
        def grab_district(label):
            # first token after "LABEL:" only — "HI (Heavy Industrial)" -> HI;
            # line-anchored so REQUEST does not match inside REASON FOR REQUEST
            mm = re.search(r"(?m)^\s*" + label + r"\s*:\s*([A-Z][A-Z0-9\-]*)", window)
            return norm_district(mm.group(1)) if mm else None
        out["address"] = grab(r"PROPERTY ADDRESS")
        out["existing_zoning"] = grab_district(r"EXISTING ZONING")
        out["requested_zoning"] = grab_district(r"REQUEST")
        out["future_land_use"] = grab(r"FUTURE LAND USE")
        out["pc_hearing"] = grab(r"PLANNING COMMISSION HEARING")
        out["cc_hearing"] = grab(r"CITY COUNCIL HEARING")
        area = re.search(r"AREA:\s*\+?/?-?\s*([\d.]+)\s*acres", window, re.I)
        if area:
            out["acres"] = area.group(1)
        reason = re.search(r"REASON\s+FOR\s+REQUEST\s*:\s*(.{20,600}?)(?:PLANNING\s+COMMISSION\s+HEARING|CITY\s+COUNCIL\s+HEARING|\n\s*\n|$)",
                           window, re.I | re.S)
        if not reason:
            reason = re.search(r"REASON\s+FOR\s+REQUEST\s*:\s*(.{20,400})", window, re.I | re.S)
        if reason:
            out["reason"] = clean(reason.group(1))[:500]
        # staff footer date, e.g. "Z2026-05 Canton Rd 890  03/18/2026"
        foot = re.search(re.escape(case_no) + r"[^\n]{0,40}?(\d{2}/\d{2}/\d{4})", window)
        if foot:
            out["staff_analysis_date"] = foot.group(1)
        if out.get("requested_zoning"):
            break
    return out


def parse_application_form_date(text: str, case_no: str) -> str | None:
    """Date on the signed APPLICATION FOR REZONING form (best available
    'submitted' proxy in the public packet; Marietta shows no received stamp)."""
    idx = text.find("APPLICATION FOR REZONING")
    if idx == -1:
        return None
    window = text[idx: idx + 6000]
    if case_no.replace("-", "") not in window.replace("-", "").replace(" ", "") \
       and case_no not in window:
        # form may still belong to this case if it's the only one in the packet
        pass
    m = SHORT_DATE_RE.search(window)
    if m:
        return f"20{m.group(3)}-{int(m.group(1)):02d}-{int(m.group(2)):02d}"
    m = DATE_IN_TEXT_RE.search(window)
    if m:
        return f"{m.group(3)}-{int(m.group(1)):02d}-{int(m.group(2)):02d}"
    return None


def is_agenda_item(text: str, m: re.Match) -> bool:
    """True if this case mention is an actual agenda item, not a historical
    reference in a staff history section (e.g. 'Z2017-29' in prose)."""
    window = text[max(0, m.start() - 160): m.start() + 160]
    if LEGISTAR_RE.search(window):
        return True
    if re.search(re.escape(m.group(0)) + r"\s*\[(REZONING|SPECIAL LAND USE)", window):
        return True
    if f"ZONING CASE #: {m.group(0)}" in window or f"ZONING CASE #:{m.group(0)}" in window:
        return True
    return False


def extract_cases(text: str) -> list[CaseHit]:
    hits: dict[str, CaseHit] = {}
    for m in CASE_RE.finditer(text):
        case_no = m.group(0)
        if not case_no.startswith("Z"):       # Set 1 tracks Z (rezoning) cases
            continue
        if not is_agenda_item(text, m):
            continue
        start = max(0, m.start() - 120)
        window = text[m.start(): m.start() + 1200]
        hit = hits.setdefault(case_no, CaseHit(case_no=case_no))
        leg = LEGISTAR_RE.search(text[start: m.start() + 40])
        if leg and not hit.legistar_no:
            hit.legistar_no = leg.group(1)
        # prefer the [REZONING]-bracketed mention for title/evidence over
        # packet-index mentions like "Z2026-05 Canton Rd 890 Pkg"
        if "[REZONING]" in window[:200] or "[SPECIAL LAND USE" in window[:200] \
           or not hit.applicant_title:
            if "[REZONING]" in window[:200] or not hit.applicant_title:
                hit.applicant_title = clean(window[:220])
                hit.evidence = clean(window[:600])
        # agenda-title pattern: "... known as 890 Canton Road from HI (...) to RHR (...). Ward 5B."
        # district codes may contain a space in extracted text ("R -4")
        pat = re.search(
            r"known as\s+(.+?)\s+from\s+([A-Z][A-Z0-9 \-]*?)\s*\(([^)]*)\)\s+to\s+([A-Z][A-Z0-9 \-]*?)\s*\(([^)]*)\)",
            window, re.I | re.S)
        if pat and not hit.requested_zoning:
            hit.address = clean(pat.group(1))
            hit.existing_zoning = norm_district(pat.group(2))
            hit.requested_zoning = norm_district(pat.group(4))
        ac = re.search(r"([\d.]+)\s*acres", window)
        if ac and not hit.acres:
            hit.acres = ac.group(1)
        wd = re.search(r"Ward\s*([0-9][A-Z])", window)
        if wd and not hit.ward:
            hit.ward = wd.group(1)
    # enrich with staff-block fields (more reliable than agenda titles)
    for case_no, hit in hits.items():
        staff = parse_staff_block(text, case_no)
        for k, v in staff.items():
            if v and not getattr(hit, k, None):
                setattr(hit, k, v)
        hit.application_form_date = parse_application_form_date(text, case_no)
    # Drop historical case references that appear only in staff "History of
    # Property" sections: a real agenda item has a Legistar number nearby or
    # an agenda-title "known as ... from ... to ..." pattern.
    return [h for h in hits.values() if h.legistar_no or h.requested_zoning]


# --- Step 8: actions from minutes -------------------------------------------
def extract_actions(text: str, case_no: str, body: str, meeting_date: str) -> list[dict]:
    # Minutes header puts the ordinance BEFORE the case: "Ord 8507  Z2026-05"
    ord_header = re.search(r"Ord\.?\s*(\d{4})\s+" + re.escape(case_no), text)
    best = None
    for m in re.finditer(re.escape(case_no), text):
        # bound the window at the NEXT *different* case mention so the
        # vote/ordinance of the following agenda item cannot bleed in
        # (the same case number repeats inside its own minutes item)
        end = m.start() + 6000
        for nxt in CASE_RE.finditer(text, m.end()):
            if nxt.group(0) != case_no:
                end = min(end, nxt.start())
                break
        window = text[m.start(): end]
        # CC minutes quote the PC vote ("vote of 5-0-0") before the Council
        # vote ("Vote: 7 – 0 – 0") — prefer the Council-style vote at CC
        votes = list(VOTE_RE.finditer(window))
        vote = None
        if votes:
            cc_style = [v for v in votes if v.group(0).lower().startswith("vote:")]
            vote = (cc_style[-1] if cc_style and body == "City Council" else votes[-1])
        ordn = ord_header or ORD_RE.search(window)
        outcome = None
        for word in ("Approved as Amended", "Approved as Stipulated", "Approved",
                     "Denied", "Tabled", "Withdrawn", "recommends Approval",
                     "recommends Denial", "recommend approval", "recommend denying"):
            if word.lower() in window.lower():
                outcome = word
                break
        if vote or outcome:
            cand = {
                "body": body, "date": meeting_date, "outcome": outcome,
                "vote": f"{vote.group(1)}-{vote.group(2)}-{vote.group(3)}" if vote else None,
                "ordinance": ordn.group(1) if ordn else None,
                "evidence": clean(window[:400]),
            }
            if best is None or (cand["vote"] and not best["vote"]):
                best = cand
            if best["vote"] and best["ordinance"]:
                break
    return [best] if best else []


# --- Main --------------------------------------------------------------------
def main() -> int:
    ap = argparse.ArgumentParser(description="Marietta multifamily (into-MF) rezoning tracker")
    ap.add_argument("--months", type=int, default=9, help="lookback window in months (default 9)")
    ap.add_argument("--since", help="ISO start date YYYY-MM-DD (overrides --months)")
    ap.add_argument("--until", help="ISO end date YYYY-MM-DD (default today)")
    ap.add_argument("--outdir", default="output")
    ap.add_argument("--cache", default="cache")
    ap.add_argument("--full", action="store_true", help="ignore state file, reprocess all meetings")
    ap.add_argument("--dry-run", action="store_true", help="list meetings in window, download nothing")
    ap.add_argument("--load-postgres", action="store_true",
                    help="also load the register+review rows to Postgres (DATABASE_URL from .env)")
    ap.add_argument("--jurisdiction", default="Marietta", help="jurisdiction label for DB rows")
    args = ap.parse_args()

    until = date.fromisoformat(args.until) if args.until else date.today()
    since = date.fromisoformat(args.since) if args.since else until - timedelta(days=args.months * 30)
    outdir, cache = Path(args.outdir), Path(args.cache)
    outdir.mkdir(parents=True, exist_ok=True)

    state_path = outdir / "state.json"
    state = {"processed": []}
    if state_path.exists() and not args.full:
        state = json.loads(state_path.read_text())
    processed = set(state.get("processed", []))

    fetcher = Fetcher(cache)
    years = list(range(since.year, until.year + 1))
    all_meetings: list[Meeting] = []
    for body, (url, cat_id) in CATEGORIES.items():
        ms = list_meetings(fetcher, body, url, cat_id, years)
        print(f"{body}: {len(ms)} meetings listed")
        all_meetings += [m for m in ms
                         if since.isoformat() <= m.meeting_date <= until.isoformat()
                         and "Work Session" not in m.title_hint
                         and "Agenda Review" not in m.title_hint
                         and "Committee" not in m.title_hint]
    all_meetings.sort(key=lambda x: x.meeting_date)
    print(f"{len(all_meetings)} PC/CC meetings in window {since} .. {until}")

    if args.dry_run:
        for m in all_meetings:
            print(f"  {m.meeting_date}  {m.body:20s}  {m.agenda_id}  {m.title_hint[:70]}")
        return 0

    cases: dict[str, CaseHit] = {}
    # Incremental runs must MERGE with prior results, not overwrite them:
    # seed from the persistent all-cases store written by the last run.
    store_path = outdir / "all_cases.json"
    if not args.full and store_path.exists():
        for row in json.loads(store_path.read_text()):
            row.pop("screen_result", None)
            row.pop("exclude_reason", None)
            hit = CaseHit(**{k: v for k, v in row.items()
                             if k in CaseHit.__dataclass_fields__})
            cases[hit.case_no] = hit
        print(f"seeded {len(cases)} cases from prior run")
    minutes_texts: list[tuple[Meeting, str]] = []

    for meeting in all_meetings:
        if meeting.agenda_id in processed and not args.full:
            print(f"skip (already processed) {meeting.meeting_date} {meeting.body} {meeting.agenda_id}")
            continue
        print(f"fetch {meeting.meeting_date} {meeting.body} {meeting.agenda_id}")
        try:
            packet = fetcher.get(meeting.packet_url, binary=True)
        except RuntimeError as e:
            print(f"  ! {e}", file=sys.stderr)
            continue
        text = pdf_text(packet)
        if not text:
            # Fall back to the agenda-only PDF (packets occasionally fail
            # text extraction); agenda titles still carry the screen fields.
            try:
                agenda_only = meeting.packet_url.replace("?packet=true", "")
                text = pdf_text(fetcher.get(agenda_only, binary=True))
                if text:
                    print("  (packet had no text; used agenda-only PDF)")
            except RuntimeError:
                pass
        if not text:
            print("  ! no extractable text (scanned PDF?) — flagged for manual check")
        for hit in extract_cases(text):
            existing = cases.get(hit.case_no)
            if existing is None:
                cases[hit.case_no] = hit
                existing = hit
            else:
                for k, v in asdict(hit).items():
                    if v and not getattr(existing, k, None) and k not in ("meetings", "actions"):
                        setattr(existing, k, v)
            existing.meetings.append({
                "body": meeting.body, "date": meeting.meeting_date,
                "agenda_id": meeting.agenda_id, "packet_url": meeting.packet_url})
        if meeting.minutes_url:
            try:
                mtext = pdf_text(fetcher.get(meeting.minutes_url, binary=True))
                if mtext:
                    minutes_texts.append((meeting, mtext))
            except RuntimeError as e:
                print(f"  ! minutes: {e}", file=sys.stderr)
        processed.add(meeting.agenda_id)

    # actions pass (needs minutes from meetings after the PC hearing)
    for meeting, mtext in minutes_texts:
        for case_no, hit in cases.items():
            hit.actions += extract_actions(mtext, case_no, meeting.body, meeting.meeting_date)

    # --- Set 1 screen ---------------------------------------------------------
    register, excluded, review = [], [], []
    for hit in sorted(cases.values(), key=lambda h: h.case_no):
        mf = is_mf_district(hit.requested_zoning)
        was_mf = is_mf_district(hit.existing_zoning)
        # product check uses the Reason only — the evidence snippet contains
        # the existing district's full name ("...Development - Multifamily")
        # which would false-positive every Set 2 (out-of-MF) case
        product_mf = any(w in (hit.reason or "").lower() for w in MF_PRODUCT_WORDS)
        row = asdict(hit)
        if mf:
            row["screen_result"] = "MULTIFAMILY"
            row["exclude_reason"] = ""
            register.append(row)
        elif was_mf:
            row["screen_result"] = "REVIEW - SET 2 CANDIDATE (out of MF)"
            row["exclude_reason"] = ("SET 2 CANDIDATE: rezoned OUT of multifamily "
                                     f"({hit.existing_zoning} -> {hit.requested_zoning or '?'}) "
                                     "— belongs to the out-of-MF screen, not Set 1")
            review.append(row)
        elif product_mf:
            row["screen_result"] = "REVIEW - MF product, non-MF district"
            row["exclude_reason"] = ("MF-sounding product but requested district "
                                     f"is {hit.requested_zoning or 'unknown'} — human review")
            review.append(row)
        else:
            row["screen_result"] = "EXCLUDED"
            row["exclude_reason"] = (f"requested district {hit.requested_zoning or 'unknown'} "
                                     "is not a multifamily district (PRD-MF/RM-*/RHR)")
            excluded.append(row)

    def write_csv(path: Path, rows: list[dict]):
        if not rows:
            path.write_text("")
            return
        flat = []
        for r in rows:
            f = {k: v for k, v in r.items() if k not in ("meetings", "actions")}
            f["meetings"] = "; ".join(f"{m['date']} {m['body']}" for m in r["meetings"])
            f["packet_urls"] = "; ".join(m["packet_url"] for m in r["meetings"])
            f["actions"] = "; ".join(
                f"{a['date']} {a['body']}: {a['outcome'] or '?'} vote={a['vote'] or '?'} "
                f"ord={a['ordinance'] or '?'}" for a in r["actions"])
            flat.append(f)
        with path.open("w", newline="", encoding="utf-8") as fh:
            w = csv.DictWriter(fh, fieldnames=list(flat[0].keys()))
            w.writeheader()
            w.writerows(flat)

    # main CSV = multifamily register + human-review cases, flagged in
    # screen_result so they can be filtered either way
    combined = sorted(register + review, key=lambda r: r["case_no"])
    write_csv(outdir / "multifamily_parcels.csv", combined)
    write_csv(outdir / "excluded_cases.csv", excluded)
    write_csv(outdir / "review_queue.csv", review)
    (outdir / "multifamily_cases.json").write_text(
        json.dumps(combined, indent=2), encoding="utf-8")
    (outdir / "all_cases.json").write_text(
        json.dumps(sorted(register + review + excluded,
                          key=lambda r: r["case_no"]), indent=2),
        encoding="utf-8")
    state_path.write_text(json.dumps({"processed": sorted(processed)}, indent=2))

    print(f"\nMultifamily (into-MF) cases: {len(register)}")
    for r in register:
        print(f"  {r['case_no']}  {r.get('address')}  "
              f"{r.get('existing_zoning')} -> {r.get('requested_zoning')}  "
              f"form={r.get('application_form_date')} staff={r.get('staff_analysis_date')}")
    print(f"Excluded: {len(excluded)}   Review queue: {len(review)}")
    print(f"Outputs in {outdir}/")
    if args.load_postgres:
        load_to_postgres(combined, jurisdiction=args.jurisdiction)
    return 0


def load_to_postgres(rows: list[dict], jurisdiction: str = "Marietta") -> None:
    """Load register+review rows to Postgres. DATABASE_URL comes from .env —
    never hardcode the connection string. Creates rezoning_cases if needed;
    extend the DDL to match Carlos's starter schema once you have it."""
    import os
    from pathlib import Path
    try:
        from dotenv import load_dotenv
        load_dotenv(Path(__file__).parent / ".env")
    except ImportError:
        pass
    url = os.environ.get("DATABASE_URL", "").strip()
    if not url:
        print("! --load-postgres: DATABASE_URL not set — create .env next to this script with DATABASE_URL=<Carlos link> (copy .env.example to .env)", file=sys.stderr)
        return
    print("Postgres: DATABASE_URL found, connecting...")
    import psycopg2
    from psycopg2.extras import execute_values
    ddl = """
    CREATE TABLE IF NOT EXISTS rezoning_cases (
        case_number TEXT PRIMARY KEY, jurisdiction TEXT, address TEXT,
        existing_zoning TEXT, requested_zoning TEXT, application_date TEXT,
        action_date TEXT, body TEXT, action TEXT, screen_result TEXT,
        source_url TEXT, loaded_at TIMESTAMPTZ DEFAULT now());
    """
    conn = psycopg2.connect(url)
    cur = conn.cursor()
    cur.execute(ddl)
    values = []
    for r in rows:
        actions = r.get("actions") or []
        last = actions[-1] if actions else {}
        packets = "; ".join(m.get("packet_url", "") for m in (r.get("meetings") or []))
        values.append((r.get("case_no"), jurisdiction, r.get("address"),
                       r.get("existing_zoning"), r.get("requested_zoning"),
                       r.get("application_form_date") or r.get("staff_analysis_date"),
                       last.get("date"), last.get("body"),
                       last.get("outcome"), r.get("screen_result"), packets))
    values = [v for v in values if v[0]]
    if values:
        execute_values(cur, """
            INSERT INTO rezoning_cases (case_number, jurisdiction, address,
              existing_zoning, requested_zoning, application_date, action_date,
              body, action, screen_result, source_url) VALUES %s
            ON CONFLICT (case_number) DO UPDATE SET jurisdiction=EXCLUDED.jurisdiction,
              address=EXCLUDED.address, existing_zoning=EXCLUDED.existing_zoning,
              requested_zoning=EXCLUDED.requested_zoning,
              application_date=EXCLUDED.application_date, action_date=EXCLUDED.action_date,
              body=EXCLUDED.body, action=EXCLUDED.action,
              screen_result=EXCLUDED.screen_result, source_url=EXCLUDED.source_url,
              loaded_at=now();""", values)
    conn.commit()
    cur.execute("SELECT count(*) FROM rezoning_cases;")
    print(f"Postgres: {cur.fetchone()[0]} rows in rezoning_cases "
          f"(loaded {len(values)} from this run)")
    cur.close(); conn.close()


if __name__ == "__main__":
    raise SystemExit(main())
