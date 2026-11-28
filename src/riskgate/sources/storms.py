"""NOAA NCEI Storm Events Database, county-zone events for one state and a range of years."""
from __future__ import annotations

import csv
import gzip
import io
import re

from .. import db
from . import fetch

INDEX = "https://www.ncei.noaa.gov/pub/data/swdi/stormevents/csvfiles/"
MULT = {"K": 1e3, "M": 1e6, "B": 1e9}


def _damage(v: str):
    v = (v or "").strip().upper()
    if not v:
        return None
    m = re.fullmatch(r"([\d.]+)([KMB]?)", v)
    return float(m.group(1)) * MULT.get(m.group(2), 1) if m else None


def _file_for(year: int, listing: str) -> str:
    # File names carry a creation date that changes when NOAA republishes, so look it up.
    names = re.findall(rf"StormEvents_details-ftp_v1\.0_d{year}_c\d+\.csv\.gz", listing)
    if not names:
        raise FileNotFoundError(f"no Storm Events details file for {year}")
    return sorted(names)[-1]


def load(conn, state_fips: str, years: range) -> int:
    listing = fetch(INDEX).decode("utf-8", "replace")
    total = 0
    for year in years:
        url = INDEX + _file_for(year, listing)
        with db.ingest(conn, "noaa_storm_events", url, {"state": state_fips, "year": year}) as log:
            raw = fetch(url)
            log["sha256"] = db.sha256_bytes(raw)
            rows = []
            for rec in csv.DictReader(io.StringIO(gzip.decompress(raw).decode("latin-1"))):
                if rec["STATE_FIPS"].zfill(2) != state_fips or rec["CZ_TYPE"] != "C":
                    continue  # county events only; forecast zones don't map to counties
                rows.append({
                    "event_id": int(rec["EVENT_ID"]),
                    "state_fips": state_fips,
                    "county_fips": state_fips + rec["CZ_FIPS"].zfill(3),
                    "event_type": rec["EVENT_TYPE"],
                    "begin_year": int(rec["BEGIN_YEARMONTH"][:4]),
                    "damage_property": _damage(rec.get("DAMAGE_PROPERTY")),
                    "injuries": int(rec.get("INJURIES_DIRECT") or 0),
                    "deaths": int(rec.get("DEATHS_DIRECT") or 0),
                })
            log["rows"] = db.upsert(conn, "raw.storm_events", ["event_id"], rows)
            total += log["rows"]
    return total
