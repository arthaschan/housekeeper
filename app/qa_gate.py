"""问答并发保护：把「同步调用大模型的问答」隔离到专用线程池，并限流排队。

为什么需要
----------
1. 每次问答都要同步调用外部大模型 3–6 秒；而普通接口只要 5–10ms。
2. 之前问答直接跑在 Starlette 默认线程池（40 线程）里：同时有 30+ 人提问，
   40 个线程全被问答占住，其他接口（首页、目录、meta…）只能排队，整站变慢。
3. 现在问答路由改成 async，真正的答题函数放到本模块的专用线程池执行
   （线程数 = QA_MAX_CONCURRENT，每个 worker 进程各一份），排队发生在事件
   循环里而不是占着线程；超过队列上限或排队超时立刻返回 429 和中文提示，
   让用户「稍等再试」，而不是把全站拖垮。

配置（环境变量，见 app/config.py）
----------------------------------
QA_MAX_CONCURRENT  每个进程同时进行的问答数，默认 6
QA_QUEUE_MAX       每个进程允许排队的问答数，默认 40
QA_QUEUE_TIMEOUT   排队最长等待秒数，默认 30
"""
from __future__ import annotations

import asyncio
import threading
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from typing import Any, Callable

from app import config

#: 排队已满 / 排队超时抛这个，由 app/main.py 统一转成 HTTP 429。
BUSY_MSG = "当前提问人数较多，请稍等片刻再试。"
BUSY_MSG_QUEUE_FULL = "当前提问人数较多，排队已满，请稍后再试。"


class QaBusy(Exception):
    """问答并发保护触发（队列满或排队超时）。"""


class QaGate:
    """进程内问答闸门：专用线程池 + 信号量 + 有界排队。"""

    def __init__(self, max_concurrent: int = 6, queue_max: int = 40, queue_timeout: float = 30.0):
        self.max_concurrent = max(1, int(max_concurrent))
        self.queue_max = max(0, int(queue_max))
        self.queue_timeout = max(0.0, float(queue_timeout))
        self._executor = ThreadPoolExecutor(
            max_workers=self.max_concurrent, thread_name_prefix="qa",
        )
        self._sem: asyncio.Semaphore | None = None
        self._sem_loop: asyncio.AbstractEventLoop | None = None
        self._waiting = 0          # 正在排队的数量（不含正在执行的）
        self._active = 0           # 正在执行的数量（统计用，单事件循环内读写）
        self._lock = threading.Lock()

    def _semaphore(self) -> asyncio.Semaphore:
        """每个事件循环各自一个信号量（uvicorn 每 worker 一个循环；测试里可能多次重建）。"""
        loop = asyncio.get_running_loop()
        if self._sem is None or self._sem_loop is not loop:
            self._sem = asyncio.Semaphore(self.max_concurrent)
            self._sem_loop = loop
        return self._sem

    async def run(self, fn: Callable[..., Any], *args, **kwargs) -> Any:
        """在受保护的情况下执行阻塞函数 ``fn(*args, **kwargs)``；满/超时抛 :class:`QaBusy`。"""
        loop = asyncio.get_running_loop()
        sem = self._semaphore()
        # 快路径：有空闲名额，直接占上（单事件循环内判断与 acquire 之间没有 await，无竞态）
        if sem.locked():
            with self._lock:
                if self._waiting >= self.queue_max:
                    raise QaBusy(BUSY_MSG_QUEUE_FULL)
                self._waiting += 1
            try:
                try:
                    await asyncio.wait_for(sem.acquire(), timeout=self.queue_timeout)
                except asyncio.TimeoutError:
                    raise QaBusy(BUSY_MSG) from None
            finally:
                with self._lock:
                    self._waiting -= 1
        else:
            await sem.acquire()
        self._active += 1
        try:
            if args or kwargs:
                fn = partial(fn, *args, **kwargs)  # type: ignore[assignment]
            return await loop.run_in_executor(self._executor, fn)
        finally:
            self._active -= 1
            sem.release()

    def stats(self) -> dict:
        return {
            "max_concurrent": self.max_concurrent,
            "queue_max": self.queue_max,
            "queue_timeout": self.queue_timeout,
            "active": self._active,
            "waiting": self._waiting,
        }


_gate: QaGate | None = None
_gate_pid: int | None = None


def get_gate() -> QaGate:
    """本进程的问答闸门（懒加载：fork/测试重建环境后按最新配置创建）。"""
    global _gate, _gate_pid
    import os

    pid = os.getpid()
    if _gate is None or _gate_pid != pid:
        _gate = QaGate(config.QA_MAX_CONCURRENT, config.QA_QUEUE_MAX, config.QA_QUEUE_TIMEOUT)
        _gate_pid = pid
    return _gate


def reset_gate() -> None:
    """测试/重载配置时丢弃旧闸门。"""
    global _gate, _gate_pid
    _gate = None
    _gate_pid = None


async def run_qa(fn: Callable[..., Any], *args, **kwargs) -> Any:
    """路由层调用入口：受并发保护的问答执行。"""
    return await get_gate().run(fn, *args, **kwargs)
