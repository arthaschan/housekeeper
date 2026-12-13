"""统一模型网关。

对外只有一个 chat()：业务代码声明任务类型，网关决定用哪个模型、
失败怎么降级、花了多少钱。**业务代码里不允许出现模型名。**

降级顺序：默认模型 → 本地引擎（由调用方传入的 mock）。
最后一档不是"报错"：保险业务里「AI 没回答」比「回答得朴素一点」严重得多，
所以本地引擎必须始终给出可用的、可解释的结果。
"""
from __future__ import annotations

import threading
import time
from dataclasses import asdict, dataclass
from typing import Callable

from app import config
from app.db import insert, new_id, now_iso
from app.llm import registry

#: 在模块导入时就把 SDK 读进来，而不是等到第一次调用模型。
#: 延迟导入意味着「调用模型」这个动作还要去磁盘读 openai 包的 .py 文件；
#: 在文件访问被托管/受限的托管环境里，运行久了的进程可能读不了，
#: 报出来的却是一个和模型毫无关系的错误。启动时读一次，之后不再碰磁盘。
try:
    from openai import OpenAI
except Exception as _e:  # noqa: BLE001  —— 没装 SDK 也应能启动，走本地引擎
    OpenAI = None  # type: ignore[assignment]
    _IMPORT_ERROR = f"{type(_e).__name__}: {_e}"
else:
    _IMPORT_ERROR = ""

#: 客户端按「地址 + 密钥」复用。建客户端本身要加载 CA 证书，
#: 每次调用都新建等于每次都要读一次文件。
_CLIENTS: dict[tuple[str, str], object] = {}
_CLIENTS_LOCK = threading.Lock()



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


def _client(base_url: str, api_key: str):
    """按地址与密钥复用客户端。密钥本身不落到日志或异常信息里。"""
    if OpenAI is None:
        raise RuntimeError(f"openai SDK 不可用（{_IMPORT_ERROR}）")
    key = (base_url, api_key)
    with _CLIENTS_LOCK:
        cli = _CLIENTS.get(key)
        if cli is None:
            cli = OpenAI(api_key=api_key, base_url=base_url, timeout=90.0, max_retries=0)
            _CLIENTS[key] = cli
        return cli


def warmup() -> str:
    """启动时预热：把 SDK 与证书读进内存，返回一句可打印的状态。

    预热失败不影响启动——业务调用会照常降级到本地引擎。
    """
    if OpenAI is None:
        return f"模型 SDK 不可用（{_IMPORT_ERROR}），全部走本地引擎"
    try:
        _client("https://api.deepseek.com", "warmup-placeholder")
        _client("https://generativelanguage.googleapis.com/v1beta/openai/", "warmup-placeholder")
    except Exception as e:  # noqa: BLE001
        return f"预热未完成（{type(e).__name__}），首次调用时再试"
    _CLIENTS.clear()      # 丢掉占位客户端，别让它被误用
    return f"已预热 {len(_CLIENTS) + 2} 个供应商客户端"


def _call_api(row: dict, messages: list[dict], temperature: float, max_tokens: int,
              json_mode: bool, thinking: bool) -> tuple[str, int, int]:
    client = _client(row["base_url"], row["api_key"])

    kwargs: dict = {
        "model": row["model_id"],
        "messages": messages,
        "temperature": temperature,
        "max_tokens": max_tokens,
    }
    if json_mode:
        kwargs["response_format"] = {"type": "json_object"}

    # DeepSeek 的 V4 系列默认开思考模式，思考 token 会吃掉 max_tokens 的额度，
    # 写简报、写方案这类「只要成稿」的任务反而容易被截断成半句话。
    # 显式关掉；若供应商不认这个字段，下面的重试会退回不带它的调用。
    optional_params: list[str] = []
    if row.get("provider") == "deepseek" and not thinking:
        kwargs["extra_body"] = {"thinking": {"type": "disabled"}}
        optional_params.append("extra_body")
    elif row.get("provider") == "gemini":
        # Gemini 3/4 关不掉思考，只能把档位压到最低（low 已是它允许的最小档）
        kwargs["reasoning_effort"] = "medium" if thinking else "low"
        optional_params.append("reasoning_effort")

    try:
        resp = client.chat.completions.create(**kwargs)
    except Exception as e:  # noqa: BLE001
        msg = str(e).lower()
        reject_hint = any(k in msg for k in ("thinking", "reasoning_effort", "extra_body"))
        if optional_params and reject_hint:
            for k in optional_params:
                kwargs.pop(k, None)
            resp = client.chat.completions.create(**kwargs)
        else:
            raise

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
    thinking: bool = False,
    mock: Callable[[], str] | None = None,
    tenant_id: str = "",
    employee_id: str = "",
    source: str = "",
) -> LLMResult:
    t0 = time.time()
    row = None if config.LOCAL_ONLY else registry.active_model()

    if row:
        try:
            text, pt, ct = _call_api(row, messages, temperature, max_tokens, json_mode, thinking)
            if not text.strip():
                # 接口会以「成功」返回空正文（思考占满额度时常见）。
                # 这种稿子一旦入库就是一份空白简报，比降级糟得多。
                raise RuntimeError("模型返回空正文（思考可能占满了 max_tokens）")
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
