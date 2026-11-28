"""Census TIGER/Line block group boundaries for one state."""
from __future__ import annotations

import geopandas as gpd
from shapely.geometry import MultiPolygon

from .. import db
from . import cached

URL = "https://www2.census.gov/geo/tiger/TIGER{year}/BG/tl_{year}_{state}_bg.zip"


def load(conn, state_fips: str, year: int = 2023) -> int:
    url = URL.format(year=year, state=state_fips)
    with db.ingest(conn, "tiger_bg", url, {"state": state_fips, "year": year}) as log:
        path = cached(url, f"tl_{year}_{state_fips}_bg.zip")
        log["sha256"] = db.sha256_bytes(path.read_bytes())
        gdf = gpd.read_file(f"zip://{path}")
        if gdf.crs is None or gdf.crs.to_epsg() != 4269:
            gdf = gdf.to_crs(4269)
        rows = [{
            "geoid": r.GEOID, "statefp": r.STATEFP, "countyfp": r.COUNTYFP, "tractce": r.TRACTCE,
            "geom": (r.geometry if r.geometry.geom_type == "MultiPolygon" else MultiPolygon([r.geometry])).wkb,
        } for r in gdf.itertuples()]
        log["rows"] = db.upsert(conn, "tiger.bg", ["geoid"], rows, geom={"geom": "ST_SetSRID(ST_GeomFromWKB(%s), 4269)"})
    return log["rows"]
