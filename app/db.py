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
from app import config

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


def insert_many(table: str, rows: list[dict]) -> None:
    """批量插入走单事务。逐行 insert() 在 WAL 下每块都要一次提交，
    导入上千篇文档时会慢一个数量级。rows 必须有相同的键顺序。"""
    if not rows:
        return
    cols = ", ".join(rows[0])
    marks = ", ".join(["?"] * len(rows[0]))
    with tx() as c:
        c.executemany(
            f"INSERT INTO {table} ({cols}) VALUES ({marks})",
            [tuple(r.values()) for r in rows],
        )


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


#: 老库里的 chunk_fts 是「外部内容表、只有 text/heading 两列」，需要原地升级。
#: 与 schema.sql 末尾保持一致，迁移时用同一段 DDL 重建。
_FTS_DDL = """
CREATE VIRTUAL TABLE IF NOT EXISTS chunk_fts USING fts5(
    text, heading, title, tokenize='trigram'
);
CREATE TRIGGER IF NOT EXISTS chunk_fts_ai AFTER INSERT ON chunk BEGIN
    INSERT INTO chunk_fts(rowid, text, heading, title)
    VALUES (new.rowid, new.text, new.heading,
            (SELECT title FROM document WHERE id = new.doc_id));
END;
CREATE TRIGGER IF NOT EXISTS chunk_fts_ad AFTER DELETE ON chunk BEGIN
    DELETE FROM chunk_fts WHERE rowid = old.rowid;
END;
"""

#: 早期版本用 FTS5 的 'delete' 命令做删除，在 trigram 表上会报 SQL logic error，
#: 导致「移除文档」500。老库启动时就地把这个触发器换掉。
_FTS_DEL_TRIGGER_DDL = """
CREATE TRIGGER IF NOT EXISTS chunk_fts_ad AFTER DELETE ON chunk BEGIN
    DELETE FROM chunk_fts WHERE rowid = old.rowid;
END;
"""


def _migrate_fts_delete_trigger(c: sqlite3.Connection) -> None:
    row = c.execute(
        "SELECT sql FROM sqlite_master WHERE type = 'trigger' AND name = 'chunk_fts_ad'"
    ).fetchone()
    if row and "chunk_fts(chunk_fts, rowid" in (row[0] or ""):
        c.execute("DROP TRIGGER IF EXISTS chunk_fts_ad")
        c.executescript(_FTS_DEL_TRIGGER_DDL)
        c.commit()


def rebuild_fts() -> int:
    """让 FTS 候选索引与 chunk 表对齐（老库升级、脚本批量导入后自愈）。

    数量一致时直接返回，避免每次启动都重建几万条 trigram 索引；
    结构落后（缺 title 列）时先删旧表与旧触发器再按当前定义重建。
    """
    try:
        with conn() as c:
            _migrate_fts_delete_trigger(c)
            cols = [r[1] for r in c.execute("PRAGMA table_info(chunk_fts)")]
            n_chunk = c.execute("SELECT COUNT(*) FROM chunk").fetchone()[0]
            n_fts = c.execute("SELECT COUNT(*) FROM chunk_fts").fetchone()[0]
            if "title" in cols and n_chunk == n_fts:
                return n_fts
            # contentful FTS5 不支持 delete-all；重建表最干净。
            # 触发器必须一起换，否则旧的两列触发器会往三列索引里写。
            c.execute("DROP TRIGGER IF EXISTS chunk_fts_ai")
            c.execute("DROP TRIGGER IF EXISTS chunk_fts_ad")
            c.execute("DROP TABLE IF EXISTS chunk_fts")
            c.executescript(_FTS_DDL)
            rows = c.execute(
                "SELECT c.rowid, c.text, c.heading, d.title "
                "FROM chunk c JOIN document d ON d.id = c.doc_id"
            )
            # 分批取、分批提交：大库（几十万块）一次性 fetchall 会吃掉几百 MB 内存，
            # 且单个大事务会把 WAL 撑得很大、中途失败就全白做。
            done = 0
            while True:
                batch = rows.fetchmany(5000)
                if not batch:
                    break
                c.executemany(
                    "INSERT INTO chunk_fts(rowid, text, heading, title) VALUES (?,?,?,?)", batch
                )
                c.commit()
                done += len(batch)
                if done % 50000 < 5000:
                    print(f"[db] FTS 索引重建中：{done} 块", flush=True)
            c.commit()
        return scalar("SELECT COUNT(*) FROM chunk_fts", default=0)
    except (sqlite3.OperationalError, sqlite3.DatabaseError) as e:
        # FTS5 不可用（极旧的 SQLite）或索引损坏时退回顺序扫描，不能因此起不来
        print(f"[db] FTS 索引不可用，检索将退回顺序扫描：{e}")
        return 0


def fts_enabled() -> bool:
    """DISABLE_FTS=1 时完全不建 FTS 索引，检索直接走顺序扫描。

    语料只有几百段时顺序扫描足够快；某些 SQLite 版本的 FTS5 trigram 在删除时
    出现过索引损坏，线上可用这个开关绕开。
    """
    return config._env("DISABLE_FTS", "0").lower() not in ("1", "true", "yes", "on")


def _schema_without_fts(sql: str) -> str:
    marker = "-- ------------------------------------------------------------\n-- 检索候选层"
    idx = sql.find(marker)
    return sql[:idx] if idx > 0 else sql


def _drop_fts(c: sqlite3.Connection) -> None:
    """关闭 FTS 时把旧库里的虚拟表、影子表与触发器一并清掉。

    只删触发器不够：旧触发器会继续在 chunk 的增删上执行并引用已不存在的索引；
    只删虚拟表也不够：TRIGGER IF NOT EXISTS 不会覆盖旧定义，留着仍会报 SQL logic error。
    """
    for trg in ("chunk_fts_ai", "chunk_fts_ad"):
        c.execute(f"DROP TRIGGER IF EXISTS {trg}")
    c.execute("DROP TABLE IF EXISTS chunk_fts")
    for shadow in ("data", "idx", "content", "docsize", "config"):
        try:
            c.execute(f"DROP TABLE IF EXISTS chunk_fts_{shadow}")
        except sqlite3.DatabaseError:
            pass


def _migrate_calendar_columns(c: sqlite3.Connection) -> None:
    """老库补日历来源列：共享日程（后台 Excel 导入）与个人日程分开标记。"""
    cols = {r[1] for r in c.execute("PRAGMA table_info(calendar_event)")}
    if not cols:
        return
    changed = False
    if "source" not in cols:
        c.execute("ALTER TABLE calendar_event ADD COLUMN source TEXT NOT NULL DEFAULT 'manual'")
        changed = True
    if "batch_id" not in cols:
        c.execute("ALTER TABLE calendar_event ADD COLUMN batch_id TEXT DEFAULT ''")
        changed = True
    if changed:
        c.commit()


def _migrate_role_perms(c: sqlite3.Connection) -> None:
    """知识库导入改为仅系统管理员：把旧角色里的 kb.manage 去掉。

    权限判断已改为 require_admin，这里同步清掉种子/旧库中的残留，
    避免角色编辑界面继续展示一个不再生效的权限。
    """
    try:
        rows = c.execute("SELECT code, perms FROM role").fetchall()
    except sqlite3.OperationalError:
        return
    changed = False
    for code, raw in rows:
        if code == "admin":
            continue
        try:
            perms = json.loads(raw or "[]")
        except ValueError:
            continue
        if "kb.manage" in perms:
            clean = [p for p in perms if p != "kb.manage"]
            c.execute(
                "UPDATE role SET perms = ? WHERE code = ?",
                (json.dumps(clean, ensure_ascii=False), code),
            )
            changed = True
    if changed:
        c.commit()


def _migrate_role_names(c: sqlite3.Connection) -> None:
    """内置角色改名迁移：advisor 由「顾问」改名为「业务」（不动管理员自定义的其他角色名）。"""
    try:
        cur = c.execute("UPDATE role SET name = '业务' WHERE code = 'advisor' AND name = '顾问'")
        if cur.rowcount:
            c.commit()
    except sqlite3.OperationalError:
        return


#: 检索归一版本：v1 = 文档向量与 token_len 按「繁简统一 + 粤语词书面化」重算
_ZH_INDEX_VERSION = 1


def _migrate_tenant_code(c: sqlite3.Connection) -> None:
    """正式团队代码由 yunzhou 改为 zeto（只改 code；tenant.id 与外键保持不变）。"""
    try:
        cur = c.execute(
            "UPDATE tenant SET code = 'zeto' WHERE code = 'yunzhou' "
            "AND NOT EXISTS (SELECT 1 FROM tenant WHERE code = 'zeto')"
        )
        if cur.rowcount:
            c.commit()
    except sqlite3.OperationalError:
        return


def _migrate_zh_index(c: sqlite3.Connection) -> None:
    """老库升级：按新的中文规范化重新计算 chunk 向量与 token_len。

    tokenize() 现在先把繁体转简体、粤语词换书面语，旧向量/旧 token_len 与新提问
    不在同一字面空间里，不重算会导致向量相似度失效。253 段量级只需几十毫秒。
    """
    ver = c.execute("PRAGMA user_version").fetchone()[0]
    if ver >= _ZH_INDEX_VERSION:
        return
    rows = c.execute("SELECT rowid, text, heading FROM chunk").fetchall()
    if rows:
        from app.rag.embed import embed_texts, to_blob, tokenize

        inputs = [f"{r[2]}\n{r[1]}" if r[2] else (r[1] or "") for r in rows]
        vecs = embed_texts(inputs)
        c.executemany(
            "UPDATE chunk SET embedding = ?, token_len = ? WHERE rowid = ?",
            [
                (to_blob(v), len(tokenize(r[1] or "")), r[0])
                for r, v in zip(rows, vecs)
            ],
        )
    c.execute(f"PRAGMA user_version = {_ZH_INDEX_VERSION}")
    c.commit()


def init_db(force: bool = False) -> None:
    """建表（幂等）。force=True 清空重建 —— 仅测试与本地演示使用。"""
    if force and DB_PATH.exists():
        DB_PATH.unlink()
        for suffix in ("-wal", "-shm"):
            p = DB_PATH.with_name(DB_PATH.name + suffix)
            if p.exists():
                p.unlink()
    sql = SCHEMA_PATH.read_text(encoding="utf-8")
    if not fts_enabled():
        sql = _schema_without_fts(sql)
    with conn() as c:
        # 老库要先补列，schema.sql 里基于新列的索引才能建起来
        _migrate_calendar_columns(c)
        c.executescript(sql)
        _migrate_calendar_columns(c)
        _migrate_role_perms(c)
        _migrate_role_names(c)
        _migrate_tenant_code(c)
        _migrate_zh_index(c)
        if not fts_enabled():
            _drop_fts(c)
            c.commit()
    if fts_enabled():
        rebuild_fts()
    else:
        print("[db] DISABLE_FTS 已开启：不建 FTS 索引，检索走顺序扫描")


def is_seeded() -> bool:
    try:
        return scalar("SELECT COUNT(*) FROM employee", default=0) > 0
    except sqlite3.OperationalError:
        return False
