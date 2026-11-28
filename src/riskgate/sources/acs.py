"""ACS 5-year table B25001 (total housing units) by block group: the exposure denominator."""
from __future__ import annotations

import json
import os

from .. import db
from . import fetch

URL = ("https://api.census.gov/data/{year}/acs/acs5?get=B25001_001E"
       "&for=block%20group:*&in=state:{state}&in=county:*")


def load(conn, state_fips: str, year: int = 2022) -> int:
    url = URL.format(year=year, state=state_fips)
    key = os.getenv("CENSUS_API_KEY")  # optional; the API allows light use without one
    with db.ingest(conn, "acs_b25001", url, {"state": state_fips, "year": year}) as log:
        raw = fetch(url + (f"&key={key}" if key else ""))
        log["sha256"] = db.sha256_bytes(raw)
        header, *data = json.loads(raw)
        i = {name: n for n, name in enumerate(header)}
        rows = []
        for rec in data:
            units = rec[i["B25001_001E"]]
            if units is None or int(units) < 0:   # Census uses negative sentinels for missing
                continue
            geoid = rec[i["state"]] + rec[i["county"]] + rec[i["tract"]] + rec[i["block group"]]
            rows.append({"geoid": geoid, "housing_units": int(units), "acs_year": year})
        log["rows"] = db.upsert(conn, "raw.acs_housing", ["geoid"], rows)
    return log["rows"]
