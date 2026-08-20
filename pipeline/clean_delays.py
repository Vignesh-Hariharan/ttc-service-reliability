"""
Clean the TTC subway delay extract into an analysis-ready fact table.

The published data is operational-entry data, not curated: station names are
free text (1,195 distinct strings for ~75 real stations), the line field mixes
several spellings of the same route, descriptions carry mojibake from a
latin-1/UTF-8 round trip, and two thirds of rows record incidents that caused
no delay at all.

Reads  : data/raw/subway_delays_2025plus.csv, data/raw/delay_codes.csv
Writes : data/processed/fct_delays.csv, dim_station.csv, dim_code.csv, dim_date.csv
"""

from __future__ import annotations

import csv
import re
import unicodedata
from collections import Counter
from datetime import date, datetime, timedelta
from difflib import get_close_matches
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RAW = ROOT / "data" / "raw"
OUT = ROOT / "data" / "processed"

# ---------------------------------------------------------------- reference --

# Canonical stops. The published feed also logs incidents at yards, wyes and
# mid-tunnel points, which resolve to UNMAPPED rather than being forced onto a
# station -- see normalise_station.
STATIONS: dict[str, list[str]] = {
    "YU": [
        "FINCH", "NORTH YORK CENTRE", "SHEPPARD-YONGE", "YORK MILLS", "LAWRENCE",
        "EGLINTON", "DAVISVILLE", "ST CLAIR", "SUMMERHILL", "ROSEDALE",
        "BLOOR-YONGE", "WELLESLEY", "COLLEGE", "DUNDAS", "QUEEN", "KING",
        "UNION", "ST ANDREW", "OSGOODE", "ST PATRICK", "QUEENS PARK", "MUSEUM",
        "ST GEORGE", "SPADINA", "DUPONT", "ST CLAIR WEST", "EGLINTON WEST",
        "GLENCAIRN", "LAWRENCE WEST", "YORKDALE", "WILSON", "SHEPPARD WEST",
        "DOWNSVIEW PARK", "FINCH WEST", "YORK UNIVERSITY", "PIONEER VILLAGE",
        "HIGHWAY 407", "VAUGHAN METROPOLITAN CENTRE",
    ],
    "BD": [
        "KIPLING", "ISLINGTON", "ROYAL YORK", "OLD MILL", "JANE", "RUNNYMEDE",
        "HIGH PARK", "KEELE", "DUNDAS WEST", "LANSDOWNE", "DUFFERIN",
        "OSSINGTON", "CHRISTIE", "BATHURST", "SPADINA", "ST GEORGE", "BAY",
        "BLOOR-YONGE", "SHERBOURNE", "CASTLE FRANK", "BROADVIEW", "CHESTER",
        "PAPE", "DONLANDS", "GREENWOOD", "COXWELL", "WOODBINE", "MAIN STREET",
        "VICTORIA PARK", "WARDEN", "KENNEDY",
    ],
    "SHP": ["SHEPPARD-YONGE", "BAYVIEW", "BESSARION", "LESLIE", "DON MILLS"],
}

ALL_STATIONS = sorted({s for v in STATIONS.values() for s in v})

# Free-text spellings that fuzzy matching alone resolves wrongly or not at all.
#
# Two groups matter here:
#   * Interchange shorthand. Staff log the Line 2 platform of Bloor-Yonge as
#     "BLOOR" and the Line 1 platform as "YONGE"; both are one station.
#   * 2025 renames. TTC renamed Dundas to TMU and Eglinton West to Cedarvale.
#     Both names appear in the same 18-month window, so they are folded onto the
#     historical name to keep each station's series continuous. The current name
#     is carried on dim_station for labelling.
STATION_ALIASES = {
    "BLOOR": "BLOOR-YONGE",
    "YONGE": "BLOOR-YONGE",
    "YONGE BD": "BLOOR-YONGE",
    "BLOOR BD": "BLOOR-YONGE",
    "YONGE BLOOR": "BLOOR-YONGE",
    "BLOOR YONGE": "BLOOR-YONGE",
    "YONGE-BLOOR": "BLOOR-YONGE",
    "SHEPPARD": "SHEPPARD-YONGE",
    "SHEPPARD YU": "SHEPPARD-YONGE",
    "SHEPPARD YONGE": "SHEPPARD-YONGE",
    "YONGE SHEPPARD": "SHEPPARD-YONGE",
    "TMU": "DUNDAS",
    "CEDARVALE": "EGLINTON WEST",
    "CEDARVALE YU": "EGLINTON WEST",
    "VMC": "VAUGHAN METROPOLITAN CENTRE",
    "VAUGHAN MC": "VAUGHAN METROPOLITAN CENTRE",
    "VAUGHAN METRO CENTRE": "VAUGHAN METROPOLITAN CENTRE",
    "HWY 407": "HIGHWAY 407",
    "MAIN": "MAIN STREET",
    "QUEENS PK": "QUEENS PARK",
}

# Current names for stations renamed during the window, used for display only.
STATION_CURRENT_NAME = {
    "DUNDAS": "TMU (formerly Dundas)",
    "EGLINTON WEST": "Cedarvale (formerly Eglinton West)",
}

# Entries that name a line or the network rather than a stop. These are a
# different grain -- a system-level incident -- not dirty data, so they are
# bucketed rather than force-matched onto the nearest station.
SYSTEM_WIDE_PATTERNS = (
    "YONGE UNIVERSITY AND B", "YONGE-UNIVERSITY AND B", "YONGE/UNIVERSITY AND B",
    "LINE 1", "LINE 2", "LINE 4",
    "YONGE UNIVERSITY LINE", "YONGE-UNIVERSITY LINE",
    "BLOOR DANFORTH LINE", "BLOOR-DANFORTH LINE",
    "BLOOR DANFORTH SUBWAY", "BLOOR DANFORTH AND YOU",
    "TORONTO TRANSIT COMMIS", "ENTIRE LINE", "ALL STATIONS", "SYSTEM",
)

# Line spellings observed in the feed. SRT (Scarborough RT) closed in 2023 and
# its handful of rows are miscodes; EC is not a subway line.
LINE_MAP = {
    "YU": "YU", "YUS": "YU",
    "BD": "BD",
    "SHP": "SHP", "SRT": None, "EC": None, "": None,
}

LINE_NAMES = {
    "YU": "Line 1 Yonge-University",
    "BD": "Line 2 Bloor-Danforth",
    "SHP": "Line 4 Sheppard",
    "MULTI": "Multiple lines",
}

# First letter of the delay code is the responsible department.
CATEGORY_BY_PREFIX = {
    "E": "Equipment",
    "M": "Mechanical / Customer",
    "P": "Power & Signals",
    "S": "Security & Patron",
    "T": "Transportation",
}

# Codes present in the fact feed but absent from the published lookup.
MISSING_CODE_DESCRIPTIONS = {
    "MUBIO": "BIOHAZARD / SPILL",
    "MUFL": "FLOODING",
    "PUTO": "POWER - TRANSIT OTHER",
    "SUL": "SECURITY - LEVEL CROSSING",
    "TFPD": "TRANSPORTATION - PLATFORM DOOR",
}

# Delays above this are almost always a shutdown logged as one row; they are
# kept but flagged so they can be excluded from typical-delay statistics.
OUTLIER_MINUTES = 120


# ------------------------------------------------------------------ helpers --

def fix_mojibake(text: str) -> str:
    """Repair text that was UTF-8 encoded then decoded as latin-1."""
    if not text:
        return ""
    if "Ã" in text or "â" in text:
        try:
            text = text.encode("latin-1").decode("utf-8")
        except (UnicodeEncodeError, UnicodeDecodeError):
            pass
    text = unicodedata.normalize("NFKC", text)
    return re.sub(r"\s+", " ", text).strip()


def normalise_line(raw: str) -> str | None:
    """Map a free-text line value to YU / BD / SHP / MULTI, or None to drop."""
    v = re.sub(r"[^A-Z/]", "", (raw or "").upper())
    if not v:
        return None
    parts = [p for p in v.split("/") if p]
    mapped = {LINE_MAP.get(p) for p in parts}
    mapped.discard(None)
    if not mapped:
        return None
    return mapped.pop() if len(mapped) == 1 else "MULTI"


def normalise_station(raw: str) -> str:
    """Resolve a free-text station string to a canonical stop.

    Returns a station name, SYSTEM-WIDE for line-level entries, or UNMAPPED for
    yards, wyes, decommissioned Line 3 stops and unrecoverable truncations.
    """
    s = fix_mojibake(raw).upper()
    if any(p in s for p in SYSTEM_WIDE_PATTERNS):
        return "SYSTEM-WIDE"

    s = re.sub(r"[^A-Z0-9 ]", " ", s)
    s = re.sub(r"\b(STATION|STN|SUBWAY|SUB|TO|APPROACHING|BETWEEN|B/W|PLATFORM)\b", " ", s)
    s = re.sub(r"\s+", " ", s).strip()
    if not s:
        return "UNMAPPED"

    if s in STATION_ALIASES:
        return STATION_ALIASES[s]
    if s in ALL_STATIONS:
        return s

    # Interlined / hyphenated names survive the punctuation strip as two words.
    for canon in ALL_STATIONS:
        if s == canon.replace("-", " "):
            return canon

    # Prefix match handles trailing operational notes ("KEELE EAST SIDE").
    prefix = [c for c in ALL_STATIONS if s.startswith(c.replace("-", " "))]
    if prefix:
        return max(prefix, key=len)

    close = get_close_matches(s, ALL_STATIONS, n=1, cutoff=0.86)
    return close[0] if close else "UNMAPPED"


def parse_int(value: str) -> int | None:
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return None


# -------------------------------------------------------------------- build --

def load_codes() -> dict[str, dict[str, str]]:
    codes: dict[str, dict[str, str]] = {}
    with open(RAW / "delay_codes.csv", encoding="utf-8-sig") as fh:
        for row in csv.DictReader(fh):
            code = (row.get("CODE") or "").strip().upper()
            if code:
                codes[code] = {
                    "code": code,
                    "description": fix_mojibake(row.get("DESCRIPTION", "")),
                    "category": CATEGORY_BY_PREFIX.get(code[:1], "Other"),
                    "is_documented": "true",
                }
    for code, desc in MISSING_CODE_DESCRIPTIONS.items():
        codes.setdefault(code, {
            "code": code,
            "description": desc,
            "category": CATEGORY_BY_PREFIX.get(code[:1], "Other"),
            "is_documented": "false",
        })
    return codes


def build() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    codes = load_codes()

    with open(RAW / "subway_delays_2025plus.csv", encoding="utf-8-sig") as fh:
        raw_rows = list(csv.DictReader(fh))

    stats = Counter()
    stats["read"] = len(raw_rows)
    fact: list[dict] = []
    seen_stations: set[str] = set()

    for row in raw_rows:
        line = normalise_line(row.get("Line", ""))
        if line is None:
            stats["dropped_bad_line"] += 1
            continue

        try:
            day = datetime.strptime(row["Date"].strip(), "%Y-%m-%d").date()
        except (ValueError, KeyError):
            stats["dropped_bad_date"] += 1
            continue

        time_raw = (row.get("Time") or "").strip()
        hour = parse_int(time_raw.split(":")[0]) if ":" in time_raw else None
        if hour is None or not 0 <= hour <= 23:
            stats["dropped_bad_time"] += 1
            continue

        delay = parse_int(row.get("Min Delay", "")) or 0
        gap = parse_int(row.get("Min Gap", "")) or 0
        if delay < 0 or gap < 0:
            stats["dropped_negative"] += 1
            continue

        station = normalise_station(row.get("Station", ""))
        seen_stations.add(station)
        if station == "UNMAPPED":
            stats["station_unmapped"] += 1
        elif station == "SYSTEM-WIDE":
            stats["station_system_wide"] += 1

        code = (row.get("Code") or "").strip().upper()
        meta = codes.get(code, {
            "description": "UNKNOWN CODE", "category": "Other", "is_documented": "false",
        })
        if code not in codes:
            stats["code_unknown"] += 1

        is_delay = delay > 0
        stats["service_affecting" if is_delay else "logged_no_delay"] += 1
        if delay > OUTLIER_MINUTES:
            stats["outlier"] += 1

        fact.append({
            "delay_id": row.get("_id", ""),
            "delay_date": day.isoformat(),
            "delay_hour": hour,
            "day_of_week": row.get("Day", "").strip(),
            "station": station,
            "line": line,
            "line_name": LINE_NAMES.get(line, line),
            "bound": (row.get("Bound") or "").strip().upper() or "UNKNOWN",
            "code": code,
            "code_description": meta["description"],
            "code_category": meta["category"],
            "min_delay": delay,
            "min_gap": gap,
            "is_service_affecting": "true" if is_delay else "false",
            "is_outlier": "true" if delay > OUTLIER_MINUTES else "false",
        })

    _write(OUT / "fct_delays.csv", fact)

    _write(OUT / "dim_code.csv", sorted(codes.values(), key=lambda c: c["code"]))

    station_rows = [
        {
            "station": s,
            "display_name": STATION_CURRENT_NAME.get(s, s.title()),
            "lines_served": "|".join(sorted(l for l, v in STATIONS.items() if s in v)) or "N/A",
            "is_interchange": "true" if sum(s in v for v in STATIONS.values()) > 1 else "false",
            "is_real_station": "false" if s in ("UNMAPPED", "SYSTEM-WIDE") else "true",
        }
        for s in sorted(seen_stations)
    ]
    _write(OUT / "dim_station.csv", station_rows)

    days = [datetime.strptime(r["delay_date"], "%Y-%m-%d").date() for r in fact]
    _write(OUT / "dim_date.csv", _date_dim(min(days), max(days)))

    _report(stats, fact, min(days), max(days))


def _date_dim(start: date, end: date) -> list[dict]:
    rows, cur = [], start
    while cur <= end:
        rows.append({
            "date_day": cur.isoformat(),
            "year": cur.year,
            "quarter": f"Q{(cur.month - 1) // 3 + 1}",
            "month": cur.month,
            "month_name": cur.strftime("%B"),
            "year_month": cur.strftime("%Y-%m"),
            "day_of_week": cur.strftime("%A"),
            "day_of_week_num": cur.isoweekday(),
            "is_weekend": "true" if cur.isoweekday() >= 6 else "false",
        })
        cur += timedelta(days=1)
    return rows


def _write(path: Path, rows: list[dict]) -> None:
    if not rows:
        raise ValueError(f"refusing to write empty file: {path.name}")
    with open(path, "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)
    print(f"  wrote {path.name:<20} {len(rows):>7,} rows")


def _report(stats: Counter, fact: list[dict], start: date, end: date) -> None:
    kept = len(fact)
    affecting = [r for r in fact if r["is_service_affecting"] == "true"]
    total_min = sum(r["min_delay"] for r in affecting)

    print(f"\n  window            {start} -> {end}")
    print(f"  read              {stats['read']:,}")
    print(f"  kept              {kept:,} ({kept / stats['read'] * 100:.1f}%)")
    for k in ("dropped_bad_line", "dropped_bad_date", "dropped_bad_time", "dropped_negative"):
        if stats[k]:
            print(f"  {k:<17} {stats[k]:,}")
    print(f"  system-wide       {stats['station_system_wide']:,} "
          f"({stats['station_system_wide'] / kept * 100:.1f}%)")
    print(f"  station unmapped  {stats['station_unmapped']:,} "
          f"({stats['station_unmapped'] / kept * 100:.1f}%)")
    print(f"  undocumented code {stats['code_unknown']:,}")
    print(f"\n  service-affecting {len(affecting):,} ({len(affecting) / kept * 100:.1f}%)")
    print(f"  logged, no delay  {stats['logged_no_delay']:,} "
          f"({stats['logged_no_delay'] / kept * 100:.1f}%)")
    print(f"  outliers >{OUTLIER_MINUTES}min   {stats['outlier']:,}")
    print(f"  total delay       {total_min:,} minutes "
          f"({total_min / 60 / 24:,.0f} days of cumulative delay)")


if __name__ == "__main__":
    print("cleaning TTC subway delay data")
    build()
    print("\ndone")
