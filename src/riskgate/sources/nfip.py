"""FEMA NFIP redacted claims (OpenFEMA FimaNfipClaims v2): the ground truth.

Paged through the OpenFEMA API. Field names are read defensively because OpenFEMA
has renamed fields between dataset versions; anything missing is stored as NULL.
"""
from __future__ import annotations

import json
import urllib.parse

from .. import db
from . import fetch

BASE = "https://www.fema.gov/api/open/v2/FimaNfipClaims"
PAGE = 10_000


def _num(v):
    try:
        return float(v) if v not in (None, "") else None
    except (TypeError, ValueError):
        return None


def _row(rec: dict) -> dict:
    lat, lon = _num(rec.get("latitude")), _num(rec.get("longitude"))
    bg = rec.get("censusBlockGroupFips")
    return {
        "claim_id": str(rec.get("id")),
        "state": rec.get("state"),
        "year_of_loss": int(rec["yearOfLoss"]) if rec.get("yearOfLoss") else None,
        "rated_flood_zone": rec.get("ratedFloodZone"),
        "latitude": lat, "longitude": lon,
        "bg_fips": str(bg).zfill(12) if bg else None,
        "tract_fips": str(rec["censusTract"]).zfill(11) if rec.get("censusTract") else None,
        "paid_building": _num(rec.get("amountPaidOnBuildingClaim")),
        "paid_contents": _num(rec.get("amountPaidOnContentsClaim")),
        "paid_icc": _num(rec.get("amountPaidOnIncreasedCostOfComplianceClaim")),
        "geom": f"POINT({lon} {lat})" if lat is not None and lon is not None else None,
    }


def load(conn, state_abbr: str, max_pages: int | None = None) -> int:
    flt = urllib.parse.quote(f"state eq '{state_abbr}'")
    with db.ingest(conn, "openfema_nfip_claims", BASE, {"state": state_abbr}) as log:
        total, skip, page = 0, 0, 0
        while True:
            raw = fetch(f"{BASE}?$filter={flt}&$top={PAGE}&$skip={skip}&$format=json")
            recs = json.loads(raw).get("FimaNfipClaims", [])
            if not recs:
                break
            total += db.upsert(conn, "raw.nfip_claims", ["claim_id"], [_row(r) for r in recs],
                               geom={"geom": "ST_GeomFromText(%s, 4269)"})
            conn.commit()
            skip += PAGE
            page += 1
            if max_pages and page >= max_pages:
                break
        log["rows"] = total
        log["note"] = f"{page} page(s)"
    return total
