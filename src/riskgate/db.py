"""Database helpers: connection, schema setup, idempotent upserts, provenance logging."""
from __future__ import annotations

import hashlib
import json
import os
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

import psycopg

SQL_DIR = Path(__file__).resolve().parents[2] / "sql"


def connect(dsn: str | None = None) -> psycopg.Connection:
    dsn = dsn or os.getenv("DATABASE_URL", "postgresql://postgres:postgres@127.0.0.1:5432/riskgate")
    return psycopg.connect(dsn, autocommit=False)


def init_schema(conn) -> None:
    for f in sorted(SQL_DIR.glob("*.sql")):
        conn.execute(f.read_text())
    conn.commit()


def upsert(conn, table: str, key: list[str], rows: list[dict], geom: dict[str, str] | None = None) -> int:
    """INSERT ... ON CONFLICT (key) DO UPDATE for a batch of dict rows.

    `geom` maps a column name to a SQL expression template using %s for the value,
    e.g. {"geom": "ST_SetSRID(ST_GeomFromWKB(%s), 4269)"}.
    """
    if not rows:
        return 0
    geom = geom or {}
    cols = list(rows[0].keys())
    placeholders = ", ".join(geom.get(c, "%s") for c in cols)
    updates = ", ".join(f"{c} = EXCLUDED.{c}" for c in cols if c not in key) or f"{key[0]} = EXCLUDED.{key[0]}"
    sql = (f"INSERT INTO {table} ({', '.join(cols)}) VALUES ({placeholders}) "
           f"ON CONFLICT ({', '.join(key)}) DO UPDATE SET {updates}")
    with conn.cursor() as cur:
        cur.executemany(sql, [tuple(r[c] for c in cols) for r in rows])
    return len(rows)


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


@contextmanager
def ingest(conn, source: str, location: str, params: dict | None = None):
    """Wrap a source pull with a meta.ingest_log row that records the outcome either way."""
    started = datetime.now(timezone.utc)
    log_id = conn.execute(
        "INSERT INTO meta.ingest_log (source, location, params, started_at) VALUES (%s,%s,%s,%s) RETURNING id",
        (source, location, json.dumps(params or {}), started)).fetchone()[0]
    conn.commit()
    result = {"rows": 0, "sha256": None, "note": None}
    try:
        yield result
        conn.commit()
        conn.execute("UPDATE meta.ingest_log SET rows_loaded=%s, sha256=%s, note=%s, status='ok', "
                     "finished_at=now() WHERE id=%s", (result["rows"], result["sha256"], result["note"], log_id))
        conn.commit()
    except Exception as exc:
        conn.rollback()
        conn.execute("UPDATE meta.ingest_log SET status='failed', note=%s, finished_at=now() WHERE id=%s",
                     (f"{type(exc).__name__}: {exc}"[:500], log_id))
        conn.commit()
        raise
