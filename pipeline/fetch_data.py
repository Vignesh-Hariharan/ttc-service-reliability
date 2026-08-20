"""
Download the TTC subway delay extract from City of Toronto Open Data.

Resource ids are resolved through the CKAN package API rather than hard-coded,
so the script keeps working when the city republishes the dataset (it is
refreshed monthly and the resource ids change).

Writes into data/raw/.
"""

from __future__ import annotations

import sys
import urllib.request
from pathlib import Path
from urllib.error import HTTPError, URLError

import json

ROOT = Path(__file__).resolve().parent.parent
RAW = ROOT / "data" / "raw"

CKAN = "https://ckan0.cf.opendata.inter.prod-toronto.ca/api/3/action"
PACKAGE = "ttc-subway-delay-data"

# Substring of the resource name -> local filename. Matched case-insensitively
# against CSV resources only.
WANTED = {
    "subway delay data since": "subway_delays_2025plus.csv",
    "code descriptions": "delay_codes.csv",
}

TIMEOUT = 120


def _get(url: str) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": "ttc-reliability/1.0"})
    with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
        if resp.status != 200:
            raise RuntimeError(f"HTTP {resp.status} for {url}")
        return resp.read()


def main() -> int:
    RAW.mkdir(parents=True, exist_ok=True)

    print(f"resolving resources for '{PACKAGE}'")
    try:
        meta = json.loads(_get(f"{CKAN}/package_show?id={PACKAGE}"))
    except (HTTPError, URLError, TimeoutError) as exc:
        print(f"  could not reach the CKAN API: {exc}", file=sys.stderr)
        return 1

    resources = meta["result"]["resources"]
    csvs = [r for r in resources if (r.get("format") or "").upper() == "CSV"]

    resolved: dict[str, dict] = {}
    for key, filename in WANTED.items():
        match = next((r for r in csvs if key in (r.get("name") or "").lower()), None)
        if match is None:
            print(f"  no CSV resource matching {key!r}", file=sys.stderr)
            print("  available CSV resources:", file=sys.stderr)
            for r in csvs:
                print(f"    - {r.get('name')}", file=sys.stderr)
            return 1
        resolved[filename] = match

    for filename, resource in resolved.items():
        url = resource.get("url")
        print(f"  {resource['name']}")
        try:
            payload = _get(url)
        except (HTTPError, URLError, TimeoutError) as exc:
            print(f"    download failed: {exc}", file=sys.stderr)
            return 1

        # A CKAN outage can serve an HTML error page with a 200.
        if payload[:15].lstrip().lower().startswith(b"<!doctype") or payload[:6].lower() == b"<html>":
            print("    got HTML instead of CSV -- skipping write", file=sys.stderr)
            return 1

        target = RAW / filename
        target.write_bytes(payload)
        rows = payload.count(b"\n")
        print(f"    -> {filename}  ({len(payload) / 1_048_576:.1f} MB, ~{rows:,} lines)")

    print("\ndone. next: python3 pipeline/clean_delays.py")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
