"""每日简报定时出稿。

产品承诺是「早上九点上班，打开就是今天的简报」，那出稿就不能靠人点按钮：

- 每天 08:30 自动采集 + 生成，九点打开时稿件已经在库里；
- 服务启动时先检查一次，今天没有就补一份（当天第一次开机、或重启过）。

跑在后台守护线程里。这一版没有引入 APScheduler 之类的依赖——只有一个
「每天固定时刻做一件事」的需求，一个线程加一个 Event 就够，出问题也好查。
任何异常都只打日志，绝不影响主服务。
"""
from __future__ import annotations

import os
import threading
import time
from datetime import datetime, timedelta

from app import config
from app.core.security import User, load_user
from app.db import q1

#: 出稿时刻（北京时间）。留半小时给采集与写稿，九点整读者打开就有。
DAILY_AT = (8, 30)

_stop = threading.Event()
_thread: threading.Thread | None = None

#: 多 worker 部署下的单实例保护：多个 uvicorn worker 各自启动 lifespan，
#: 谁抢到 DATA_DIR/scheduler.lock 的文件锁（flock，非阻塞）谁负责定时出稿，
#: 其他 worker 跳过。leader 进程挂了，uvicorn 重启的新 worker 会自动接手。
_lock_fh = None  # type: ignore[var-annotated]


def _editor() -> User | None:
    """挑一个能出稿的账号来署名。定时任务不是「某个人」发的，但审计要落一个 id。"""
    row = q1(
        """SELECT e.id FROM employee e
             LEFT JOIN role r ON r.code = e.role_code
            WHERE e.status = 'active'
              AND (r.perms LIKE '%intel.generate%' OR r.perms LIKE '%"*"%')
            ORDER BY CASE e.role_code WHEN 'gm' THEN 0 WHEN 'admin' THEN 1 ELSE 2 END,
                     e.created_at
            LIMIT 1"""
    )
    return load_user(row["id"]) if row else None


def run_once(tag: str = "manual") -> str:
    """出今天这一份（已存在就跳过）。返回一句人话，方便看日志。"""
    from app.modules import intel as mod

    user = _editor()
    if not user:
        return "没有具备出稿权限的账号，跳过"

    brief = mod.ensure_today(user)
    if not brief:
        return "今日简报未生成（账号无权限或生成失败）"
    return f"今日简报就绪：{brief['id']}（{brief['status']}，{brief.get('model')}）"


def _next_run(now: datetime) -> datetime:
    hour, minute = DAILY_AT
    nxt = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    return nxt if nxt > now else nxt + timedelta(days=1)


def _loop() -> None:
    # 等主服务把表建好、种子写好，再去补当天这一份
    if _stop.wait(10):
        return
    try:
        print(f"[schedule] 启动检查 → {run_once('boot')}")
    except Exception as e:  # noqa: BLE001
        print(f"[schedule] 启动检查失败：{type(e).__name__}: {e}")

    while not _stop.is_set():
        wait = (_next_run(datetime.now()) - datetime.now()).total_seconds()
        while wait > 0 and not _stop.is_set():
            time.sleep(min(wait, 30))
            wait -= 30
        if _stop.is_set():
            return
        try:
            print(f"[schedule] {datetime.now():%m-%d %H:%M} 定时出稿 → {run_once('daily')}")
        except Exception as e:  # noqa: BLE001
            print(f"[schedule] 定时出稿失败：{type(e).__name__}: {e}")


def _lock_path():
    return config.DATA_DIR / "scheduler.lock"


def _acquire_leader() -> bool:
    """尝试成为定时任务 leader；已有其他进程持锁则返回 False。"""
    global _lock_fh
    if _lock_fh is not None:
        return True
    try:
        import fcntl
    except ImportError:      # 非 POSIX 平台（如 Windows 本地开发）不抢锁
        return True
    try:
        fh = open(_lock_path(), "a+")
        try:
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except (BlockingIOError, OSError):
            fh.close()
            return False
        fh.seek(0)
        fh.truncate()
        fh.write(str(os.getpid()))
        fh.flush()
        _lock_fh = fh
        return True
    except OSError:
        # 锁文件不可写等异常：退回「本进程负责」，别让定时任务无声消失
        return True


def _release_leader() -> None:
    global _lock_fh
    fh, _lock_fh = _lock_fh, None
    if fh is None:
        return
    try:
        import fcntl

        fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
    except Exception:  # noqa: BLE001
        pass
    try:
        fh.close()
    except Exception:  # noqa: BLE001
        pass


def is_running() -> bool:
    """当前进程是否是定时任务 leader（跨 worker 查询也准确）。"""
    if _thread and _thread.is_alive():
        return True
    # 本 worker 不是 leader 时，看看锁是否被别的 worker 持有
    try:
        import fcntl

        with open(_lock_path(), "a+") as f:
            try:
                fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except (BlockingIOError, OSError):
                return True
            fcntl.flock(f.fileno(), fcntl.LOCK_UN)
            return False
    except Exception:  # noqa: BLE001
        return False


def start() -> None:
    global _thread
    if _thread and _thread.is_alive():
        return
    if not _acquire_leader():
        print("[schedule] 定时任务已由其他 worker 接管，本进程跳过（多 worker 单实例）")
        return
    _stop.clear()
    _thread = threading.Thread(target=_loop, name="intel-daily", daemon=True)
    _thread.start()


def stop() -> None:
    _stop.set()
    t = _thread
    if t and t.is_alive():
        t.join(timeout=2.0)
    _release_leader()
