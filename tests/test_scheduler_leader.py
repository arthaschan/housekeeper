"""多 worker 下定时任务单实例：只有抢到文件锁的 worker 启动定时出稿。"""
from __future__ import annotations

from app import scheduler


def test_scheduler_leader_lock_is_single_instance():
    import fcntl

    scheduler._release_leader()
    try:
        assert scheduler._acquire_leader() is True
        # 另一个 worker（新开 fd）非阻塞抢同一把锁应失败
        fh = open(scheduler._lock_path(), "a+")
        try:
            blocked = False
            try:
                fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                blocked = True
            assert blocked, "leader 持锁期间其他进程不应抢到锁"
        finally:
            fh.close()
        assert scheduler.is_running() is True
    finally:
        scheduler._release_leader()
    assert scheduler.is_running() is False, "锁释放后定时任务不应显示为运行中"


def test_start_skips_when_another_worker_holds_lock(monkeypatch):
    import fcntl

    scheduler._release_leader()
    monkeypatch.setattr(scheduler, "_loop", lambda: None)
    monkeypatch.setattr(scheduler, "_thread", None)
    # 扮演另一个 worker 的 leader：先拿到锁
    lock_fh = open(scheduler._lock_path(), "a+")
    fcntl.flock(lock_fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    try:
        scheduler.start()
        assert scheduler._thread is None, "锁被其他 worker 持有时，本 worker 不应启动调度线程"
        assert scheduler.is_running() is True, "非 leader worker 查询状态也应看到定时任务在跑"
    finally:
        fcntl.flock(lock_fh.fileno(), fcntl.LOCK_UN)
        lock_fh.close()
        scheduler._release_leader()
        monkeypatch.setattr(scheduler, "_thread", None)
    assert scheduler.is_running() is False
