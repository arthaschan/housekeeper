"""SQLite 数据访问层（沿用「AI 大总管」的实现，去掉无关依赖）。

为什么不用 ORM：每个查询都要带 tenant_id 与 ACL 条件，
显式 SQL 更容易审查「有没有漏掉 tenant_id」。
写操作统一走 tx() 保证一致性；WAL 模式下并发读不阻塞写。
"""
from __future__ import annotations

import json
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable, Iterator

from app.config import DB_PATH

SCHEMA_PATH = Path(__file__).with_name("schema.sql")

_CST = timezone(timedelta(hours=8))


def now_iso() -> str:
    """北京时间 ISO8601（秒级）。全库统一用它，避免时区混用。"""
    return datetime.now(_CST).replace(microsecond=0).isoformat()


def today() -> str:
    return datetime.now(_CST).strftime("%Y-%m-%d")


def parse_dt(s: str) -> datetime:
    return datetime.fromisoformat(s)


def new_id(prefix: str = "") -> str:
    raw = uuid.uuid4().hex[:16]
    return f"{prefix}_{raw}" if prefix else raw


def json_dumps(v: Any) -> str:
    return json.dumps(v, ensure_ascii=False, separators=(",", ":"))


def json_loads(s: str | None, default: Any = None) -> Any:
    if not s:
        return default if default is not None else {}
    try:
        return json.loads(s)
    except (ValueError, TypeError):
        return default if default is not None else {}


def _connect() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH, timeout=15.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 15000")
    conn.execute("PRAGMA journal_mode = WAL")
    return conn


@contextmanager
def conn() -> Iterator[sqlite3.Connection]:
    c = _connect()
    try:
        yield c
    finally:
        c.close()


@contextmanager
def tx() -> Iterator[sqlite3.Connection]:
    c = _connect()
    try:
        yield c
        c.commit()
    except Exception:
        c.rollback()
        raise
    finally:
        c.close()


def q(sql: str, params: Iterable = ()) -> list[dict]:
    with conn() as c:
        return [dict(r) for r in c.execute(sql, tuple(params)).fetchall()]


def q1(sql: str, params: Iterable = ()) -> dict | None:
    rows = q(sql, params)
    return rows[0] if rows else None


def scalar(sql: str, params: Iterable = (), default: Any = 0) -> Any:
    with conn() as c:
        row = c.execute(sql, tuple(params)).fetchone()
    if row is None or row[0] is None:
        return default
    return row[0]


def execute(sql: str, params: Iterable = ()) -> int:
    with tx() as c:
        cur = c.execute(sql, tuple(params))
        return cur.rowcount


def insert(table: str, data: dict) -> None:
    cols = ", ".join(data)
    marks = ", ".join(["?"] * len(data))
    with tx() as c:
        c.execute(f"INSERT INTO {table} ({cols}) VALUES ({marks})", tuple(data.values()))


def update(table: str, key: dict, data: dict) -> int:
    sets = ", ".join(f"{k}=?" for k in data)
    wheres = " AND ".join(f"{k}=?" for k in key)
    with tx() as c:
        cur = c.execute(
            f"UPDATE {table} SET {sets} WHERE {wheres}",
            tuple(data.values()) + tuple(key.values()),
        )
        return cur.rowcount


def delete(table: str, key: dict) -> int:
    wheres = " AND ".join(f"{k}=?" for k in key)
    with tx() as c:
        return c.execute(f"DELETE FROM {table} WHERE {wheres}", tuple(key.values())).rowcount


def init_db(force: bool = False) -> None:
    """建表（幂等）。force=True 清空重建 —— 仅测试与本地演示使用。"""
    if force and DB_PATH.exists():
        DB_PATH.unlink()
        for suffix in ("-wal", "-shm"):
            p = DB_PATH.with_name(DB_PATH.name + suffix)
            if p.exists():
                p.unlink()
    sql = SCHEMA_PATH.read_text(encoding="utf-8")
    with conn() as c:
        c.executescript(sql)


def is_seeded() -> bool:
    try:
        return scalar("SELECT COUNT(*) FROM employee", default=0) > 0
    except sqlite3.OperationalError:
        return False
