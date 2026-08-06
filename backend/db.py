"""SQLite helpers shared by the generator, MRP engine, agent and server."""
from __future__ import annotations

import json
import os
import sqlite3
from datetime import date, timedelta

DB_PATH = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                       "data", "compass_mrp.db")


def get_conn(db_path: str | None = None) -> sqlite3.Connection:
    path = db_path or DB_PATH
    os.makedirs(os.path.dirname(path), exist_ok=True)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def rows(conn: sqlite3.Connection, sql: str, params: tuple = ()) -> list[dict]:
    return [dict(r) for r in conn.execute(sql, params).fetchall()]


def one(conn: sqlite3.Connection, sql: str, params: tuple = ()) -> dict | None:
    r = conn.execute(sql, params).fetchone()
    return dict(r) if r else None


def insert(conn: sqlite3.Connection, table: str, rec: dict) -> None:
    cols = ", ".join(rec.keys())
    ph = ", ".join("?" for _ in rec)
    conn.execute(f"INSERT INTO {table} ({cols}) VALUES ({ph})", tuple(rec.values()))


def insert_many(conn: sqlite3.Connection, table: str, recs: list[dict]) -> None:
    for rec in recs:
        insert(conn, table, rec)


# ---- SAP-style date helpers (DATS = 'YYYYMMDD' strings) ----

def dats(d: date) -> str:
    return d.strftime("%Y%m%d")


def from_dats(s: str) -> date:
    return date(int(s[:4]), int(s[4:6]), int(s[6:8]))


def today_dats() -> str:
    return dats(date.today())


def shift(base: date, days: int) -> str:
    return dats(base + timedelta(days=days))


def pretty(s: str | None) -> str:
    if not s:
        return ""
    return f"{s[6:8]}.{s[4:6]}.{s[:4]}"


# ---- before-image snapshots for reversible actions ----

def snapshot(conn: sqlite3.Connection, table: str, where: str, params: tuple) -> dict:
    """Capture rows of one table matching a predicate, for undo."""
    return {"table": table, "where": where, "params": list(params),
            "rows": rows(conn, f"SELECT * FROM {table} WHERE {where}", params)}


def restore(conn: sqlite3.Connection, snap: dict) -> None:
    """Delete whatever matches the predicate now and re-insert the captured rows."""
    conn.execute(f"DELETE FROM {snap['table']} WHERE {snap['where']}", tuple(snap["params"]))
    insert_many(conn, snap["table"], snap["rows"])


def snap_dumps(snaps: list[dict]) -> str:
    return json.dumps(snaps)


def snap_loads(s: str) -> list[dict]:
    return json.loads(s)
