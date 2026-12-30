# TTC Subway Service Reliability

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Python 3.10+](https://img.shields.io/badge/Python-3.10%2B-3776AB.svg)](https://www.python.org/)
[![Data](https://img.shields.io/badge/Data-City%20of%20Toronto%20Open%20Data-004B87.svg)](https://open.toronto.ca/dataset/ttc-subway-delay-data/)

Analysis of every logged TTC subway delay from January 2025 to June 2026 —
40,491 incidents across Lines 1, 2 and 4. The published feed is raw operational
entry data; this repo cleans it into a star schema and answers one question:
**what actually causes subway delay, and when?**

---

## Findings

**1. Subway delay is mostly a public-health and security problem, not a
mechanical one.**

Five causes account for **32% of all delay minutes**, and none of them is
equipment failure:

| Cause | Delay minutes | Share |
| --- | ---: | ---: |
| Disorderly patron | 11,227 | 9.9% |
| Injured/ill customer — medical aid refused | 7,732 | 6.8% |
| Security — other | 5,904 | 5.2% |
| Unauthorized at track level | 5,847 | 5.2% |
| Injured/ill customer — transported | 5,443 | 4.8% |

Equipment failures account for **8.5%** of delay minutes in total. The framing
of subway reliability as an ageing-infrastructure story is not what the
incident log shows.

**2. The worst hour of the day is 05:00 — not rush hour.**

| Window | Incidents | Total delay | Mean delay |
| --- | ---: | ---: | ---: |
| 05:00 | 611 | 8,076 min | **13.2 min** |
| Rush (08:00 + 17:00) | 1,821 | 12,891 min | 7.1 min |

A delay at 05:00 lasts nearly twice as long as one at rush hour, and 32% of
those minutes come from `WORK ZONES PROBLEMS – TRACK` and `WORK VEHICLE` —
overnight maintenance running past the resumption of service. It is
overwhelmingly a weekday pattern (7,509 weekday minutes vs 567 weekend).

**3. Two thirds of logged incidents cause no delay at all.**

26,191 of 40,491 clean records (64.7%) have `Min Delay = 0`. They are logged
events, not service failures. Any analysis that counts rows rather than
delay minutes overstates disruption by roughly 3x — the single most important
modelling decision in this dataset.

**Totals:** 14,300 service-affecting incidents, 113,039 delay minutes — 78 days
of cumulative delay in 18 months.

---

## Data quality

The published feed is operational entry data and needs real cleaning. What the
pipeline handles, and why each mattered:

| Issue | Detail | Resolution |
| --- | --- | --- |
| Station free text | **1,195 distinct strings** for ~70 stations | Alias map + prefix and fuzzy matching → 1.1% unresolved |
| Interchange shorthand | `BLOOR STATION` and `YONGE BD` are both Bloor-Yonge | Folded onto one canonical stop |
| 2025 renames | Dundas → TMU, Eglinton West → Cedarvale, both names in-window | Folded onto historical name; current name kept for display |
| Line spellings | `YU`, `YUS`, `YU/BD`, `YU / BD`, `BD/YUS` | Normalised to YU / BD / SHP / MULTI |
| Invalid lines | `SRT` (closed 2023), `EC`, blank | 165 rows dropped, reported |
| Mojibake | `â` in descriptions — UTF-8 read as latin-1 | Re-decoded |
| Field truncation | Source truncates station at ~22 chars | Prefix matching recovers most |
| Undocumented codes | 5 codes absent from the published lookup | Mapped explicitly, flagged `is_documented = false` |
| Grain mismatch | Some rows name a line, not a station | Bucketed as `SYSTEM-WIDE` rather than force-matched |

99.6% of rows survive cleaning. Nothing is silently dropped — every exclusion is
counted and printed.

---

## Model

```
dim_station ──┐
dim_code ─────┼──> fct_delays
dim_date ─────┘
```

| Table | Grain | Rows |
| --- | --- | ---: |
| `fct_delays` | one logged incident | 40,491 |
| `dim_station` | one station (+ SYSTEM-WIDE, UNMAPPED) | 72 |
| `dim_code` | one delay code | 145 |
| `dim_date` | one day | 546 |

`fct_delays` carries `is_service_affecting` and `is_outlier` flags so the
zero-delay records and the 41 incidents over 120 minutes can be included or
excluded without re-running the pipeline.

## Run it

Python 3.10 or newer, standard library only; there is nothing to install.

```bash
python3 pipeline/fetch_data.py     # download from City of Toronto Open Data
python3 pipeline/clean_delays.py   # build the star schema into data/processed
```

No credentials required — the City of Toronto CKAN API is open. The city
refreshes the feed monthly, so a rerun also picks up months after June 2026.

## Source and licence

[TTC Subway Delay Data](https://open.toronto.ca/dataset/ttc-subway-delay-data/),
City of Toronto Open Data.

Contains information licensed under the
[Open Government Licence – Toronto](https://open.toronto.ca/open-data-licence/).
The tables in `data/processed/` are cleaned and reshaped versions of that data. The
City of Toronto and the TTC do not endorse this analysis.

Code in this repository is MIT licensed (see [LICENSE](LICENSE)); the data is not.
