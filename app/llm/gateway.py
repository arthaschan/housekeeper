"""统一模型网关。

对外只有一个 chat()：业务代码声明任务类型，网关决定用哪个模型、
失败怎么降级、花了多少钱。**业务代码里不允许出现模型名。**

降级顺序：默认模型 → 本地引擎（由调用方传入的 mock）。
最后一档不是"报错"：保险业务里「AI 没回答」比「回答得朴素一点」严重得多，
所以本地引擎必须始终给出可用的、可解释的结果。
"""
from __future__ import annotations

import time
from dataclasses import asdict, dataclass
from typing import Callable

from app import config
from app.db import insert, new_id, now_iso
from app.llm import registry


@dataclass
class LLMResult:
    text: str
    model: str
    task_type: str
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cost_cny: float = 0.0
    latency_ms: int = 0
    status: str = "ok"          # ok / fallback / local / error
    error: str = ""

    def as_dict(self) -> dict:
        return asdict(self)


def estimate_tokens(text: str) -> int:
    """粗略估算：中文约 1 token/字，英文约 1 token/3.5 字符。够用于成本估算。"""
    if not text:
        return 0
    cjk = sum(1 for ch in text if "\u4e00" <= ch <= "\u9fff")
    return int(cjk + (len(text) - cjk) / 3.5) + 1


def _record(res: LLMResult, *, provider: str, tenant_id: str, employee_id: str, source: str) -> None:
    try:
        insert(
            "llm_call_log",
            {
                "id": new_id("call"),
                "tenant_id": tenant_id,
                "model": res.model,
                "provider": provider,
                "task_type": res.task_type,
                "prompt_tokens": res.prompt_tokens,
                "completion_tokens": res.completion_tokens,
                "cost_cny": res.cost_cny,
                "latency_ms": res.latency_ms,
                "status": res.status,
                "employee_id": employee_id,
                "source": source,
                "created_at": now_iso(),
            },
        )
    except Exception as e:  # noqa: BLE001
        print(f"[gateway] 记账失败: {type(e).__name__}: {e}")


def _call_api(row: dict, messages: list[dict], temperature: float, max_tokens: int,
              json_mode: bool) -> tuple[str, int, int]:
    from openai import OpenAI

    client = OpenAI(
        api_key=row["api_key"],
        base_url=row["base_url"],
        timeout=90.0,
        max_retries=0,
    )
    kwargs: dict = {
        "model": row["model_id"],
        "messages": messages,
        "temperature": temperature,
        "max_tokens": max_tokens,
    }
    if json_mode:
        kwargs["response_format"] = {"type": "json_object"}
    resp = client.chat.completions.create(**kwargs)
    text = (resp.choices[0].message.content or "").strip()
    usage = getattr(resp, "usage", None)
    pt = int(getattr(usage, "prompt_tokens", 0) or 0)
    ct = int(getattr(usage, "completion_tokens", 0) or 0)
    if not pt:
        pt = estimate_tokens("".join(m.get("content", "") for m in messages))
    if not ct:
        ct = estimate_tokens(text)
    return text, pt, ct


def chat(
    task_type: str,
    messages: list[dict],
    *,
    temperature: float = 0.3,
    max_tokens: int = 1600,
    json_mode: bool = False,
    mock: Callable[[], str] | None = None,
    tenant_id: str = "",
    employee_id: str = "",
    source: str = "",
) -> LLMResult:
    t0 = time.time()
    row = None if config.LOCAL_ONLY else registry.active_model()

    if row:
        try:
            text, pt, ct = _call_api(row, messages, temperature, max_tokens, json_mode)
            cost = (pt / 1_000_000) * float(row.get("price_in") or 0) + (
                ct / 1_000_000
            ) * float(row.get("price_out") or 0)
            res = LLMResult(
                text=text,
                model=row["model_id"],
                task_type=task_type,
                prompt_tokens=pt,
                completion_tokens=ct,
                cost_cny=round(cost, 4),
                latency_ms=int((time.time() - t0) * 1000),
                status="ok",
            )
            _record(res, provider=row["provider"], tenant_id=tenant_id,
                    employee_id=employee_id, source=source)
            return res
        except Exception as e:  # noqa: BLE001
            err = f"{type(e).__name__}: {str(e)[:200]}"
            print(f"[gateway] 模型调用失败，降级本地引擎：{err}")
            fallback_text = mock() if mock else ""
            res = LLMResult(
                text=fallback_text,
                model="local-engine",
                task_type=task_type,
                latency_ms=int((time.time() - t0) * 1000),
                status="fallback",
                error=err,
            )
            _record(res, provider=row.get("provider", ""), tenant_id=tenant_id,
                    employee_id=employee_id, source=source)
            return res

    text = mock() if mock else ""
    res = LLMResult(
        text=text,
        model="local-engine",
        task_type=task_type,
        prompt_tokens=estimate_tokens("".join(m.get("content", "") for m in messages)),
        completion_tokens=estimate_tokens(text),
        latency_ms=int((time.time() - t0) * 1000),
        status="local",
    )
    return res
