"""问答并发保护：并发上限、有界排队、排队超时、429 中文提示。"""
from __future__ import annotations

import asyncio

import threading
import time

import pytest

from app.qa_gate import QaBusy, QaGate


def test_gate_caps_concurrency_and_queues_extra():
    gate = QaGate(max_concurrent=2, queue_max=2, queue_timeout=2.0)
    active = 0
    peak = 0
    lock = threading.Lock()

    def work(t: float) -> str:
        nonlocal active, peak
        with lock:
            active += 1
            peak = max(peak, active)
        time.sleep(t)
        with lock:
            active -= 1
        return "ok"

    async def main():
        return await asyncio.gather(gate.run(work, 0.15), gate.run(work, 0.15), gate.run(work, 0.1))

    assert asyncio.run(main()) == ["ok", "ok", "ok"]
    assert peak == 2, "同时执行的问答数不能超过 QA_MAX_CONCURRENT"


def test_gate_rejects_when_queue_full():
    gate = QaGate(max_concurrent=1, queue_max=1, queue_timeout=1.0)
    started = threading.Event()

    def slow() -> str:
        started.set()
        time.sleep(0.35)
        return "done"

    async def main():
        t1 = asyncio.create_task(gate.run(slow))
        await asyncio.to_thread(started.wait, 1.0)
        t2 = asyncio.create_task(gate.run(lambda: "second"))   # 占满 1 个排队位
        await asyncio.sleep(0.05)
        with pytest.raises(QaBusy):
            await gate.run(lambda: "third")                    # 队列满 → 立刻拒绝
        return await asyncio.gather(t1, t2)

    assert asyncio.run(main()) == ["done", "second"]


def test_gate_queue_timeout_raises_busy():
    gate = QaGate(max_concurrent=1, queue_max=5, queue_timeout=0.1)

    async def main():
        t1 = asyncio.create_task(gate.run(time.sleep, 0.45))
        await asyncio.sleep(0.04)
        t0 = time.monotonic()
        with pytest.raises(QaBusy):
            await gate.run(lambda: "never")
        assert 0.05 <= time.monotonic() - t0 < 0.4
        await t1

    asyncio.run(main())


def test_chat_returns_429_with_friendly_message_when_busy(client, h_advisor, monkeypatch):
    import app.qa_gate as gate_mod

    class _BusyGate:
        async def run(self, *a, **k):
            raise QaBusy("当前提问人数较多，请稍等片刻再试。")

    monkeypatch.setattr(gate_mod, "get_gate", lambda: _BusyGate())
    r = client.post("/api/chat", headers=h_advisor, json={"question": "医疗险理赔需要什么文件？", "mode": "kb"})
    assert r.status_code == 429, r.text
    body = r.json()
    assert "提问人数较多" in body["detail"] and body.get("busy") is True
    assert r.headers.get("retry-after") == "5"


def test_kb_ask_also_goes_through_gate(client, h_advisor, monkeypatch):
    import app.qa_gate as gate_mod

    monkeypatch.setattr(gate_mod, "get_gate", lambda: QaGate(max_concurrent=1, queue_max=0, queue_timeout=0.1))
    # 正常问题在闸门空闲时应正常返回
    r = client.post("/api/kb/ask", headers=h_advisor, json={"question": "医疗险理赔需要什么文件？"})
    assert r.status_code == 200, r.text
    assert r.json().get("answer")
