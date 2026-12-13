"""模型网关的请求构造：不发真实请求，只看它准备发什么。

这几条守的是一个不容易察觉的问题——DeepSeek 的 V4 系列**默认开思考模式**，
思考消耗的 token 与正文共用 `max_tokens` 额度。写简报用的是 1600 上限，
一旦思考占满，返回的正文就是空字符串或半句话，而调用本身是「成功」的。
"""
from __future__ import annotations

import sys
import types

import pytest

from app.llm import gateway


class _Completions:
    def __init__(self, sink, fail_on_extra=False):
        self.sink = sink
        self.fail_on_extra = fail_on_extra

    def create(self, **kwargs):
        self.sink.append(kwargs)
        if self.fail_on_extra and "extra_body" in kwargs:
            raise ValueError("Unrecognized request argument supplied: thinking")
        msg = types.SimpleNamespace(content="好的")
        usage = types.SimpleNamespace(prompt_tokens=10, completion_tokens=5)
        return types.SimpleNamespace(
            choices=[types.SimpleNamespace(message=msg)], usage=usage
        )


def _fake_openai(monkeypatch, sink, *, fail_on_extra=False):
    """把网关持有的 OpenAI 换成假的。

    网关在模块导入时就把 SDK 读进来了，所以这里替换的是网关里的引用，
    而不是 sys.modules['openai']——后者会让 SDK 内部的子包导入失效，
    报出「openai is not a package」这种与测试意图无关的错误。
    """
    client = types.SimpleNamespace(
        chat=types.SimpleNamespace(completions=_Completions(sink, fail_on_extra))
    )
    monkeypatch.setattr(gateway, "OpenAI", lambda **kwargs: client)
    monkeypatch.setattr(gateway, "_CLIENTS", {})


ROW = {
    "provider": "deepseek",
    "model_id": "deepseek-flash",
    "base_url": "https://api.deepseek.com",
    "api_key": "sk-测试用",
    "price_in": 2.2,
    "price_out": 8.6,
}


def test_deepseek_requests_turn_thinking_off(monkeypatch):
    """默认关闭思考：否则思考 token 会挤掉正文。"""
    sink: list[dict] = []
    _fake_openai(monkeypatch, sink)

    gateway._call_api(ROW, [{"role": "user", "content": "写一份简报"}], 0.3, 1600, False, False)

    assert sink[0]["extra_body"] == {"thinking": {"type": "disabled"}}
    assert sink[0]["model"] == "deepseek-flash"


def test_thinking_can_be_requested_explicitly(monkeypatch):
    """真要推理时（条款对比）可以显式打开，此时不下发关闭指令。"""
    sink: list[dict] = []
    _fake_openai(monkeypatch, sink)

    gateway._call_api(ROW, [{"role": "user", "content": "比较两份条款"}], 0.3, 1600, False, True)

    assert "extra_body" not in sink[0]


def test_non_deepseek_provider_never_sends_deepseek_field(monkeypatch):
    """OpenAI 不认 thinking 字段，不能把 DeepSeek 的私有参数发给它。"""
    sink: list[dict] = []
    _fake_openai(monkeypatch, sink)
    row = {**ROW, "provider": "openai", "model_id": "gpt-4o", "base_url": "https://api.openai.com/v1"}

    gateway._call_api(row, [{"role": "user", "content": "hi"}], 0.3, 100, False, False)

    assert "extra_body" not in sink[0]


def test_retries_without_thinking_field_when_provider_rejects_it(monkeypatch):
    """供应商哪天不认这个字段，要退回能用的请求，而不是直接降级到本地引擎。"""
    sink: list[dict] = []
    _fake_openai(monkeypatch, sink, fail_on_extra=True)

    text, _, _ = gateway._call_api(
        ROW, [{"role": "user", "content": "写一份简报"}], 0.3, 1600, False, False
    )

    assert text == "好的"
    assert len(sink) == 2                      # 第一次带 extra_body 失败，第二次去掉后成功
    assert "extra_body" not in sink[1]


def test_json_mode_is_sent_through(monkeypatch):
    sink: list[dict] = []
    _fake_openai(monkeypatch, sink)

    gateway._call_api(ROW, [{"role": "user", "content": "{}"}], 0.1, 50, True, False)

    assert sink[0]["response_format"] == {"type": "json_object"}


def test_gemini_gets_reasoning_effort_not_deepseek_field(monkeypatch):
    """Gemini 关不掉思考，只能压到 low；同时绝不能收到 DeepSeek 的私有字段。"""
    sink: list[dict] = []
    _fake_openai(monkeypatch, sink)
    row = {**ROW, "provider": "gemini", "model_id": "gemini-4-hydrogen",
           "base_url": "https://generativelanguage.googleapis.com/v1beta/openai/"}

    gateway._call_api(row, [{"role": "user", "content": "写简报"}], 0.3, 1600, False, False)

    assert sink[0]["reasoning_effort"] == "low"
    assert "extra_body" not in sink[0]


def test_gemini_thinking_request_raises_effort(monkeypatch):
    sink: list[dict] = []
    _fake_openai(monkeypatch, sink)
    row = {**ROW, "provider": "gemini", "model_id": "gemini-4-neon"}

    gateway._call_api(row, [{"role": "user", "content": "比较条款"}], 0.3, 1600, False, True)

    assert sink[0]["reasoning_effort"] == "medium"


def test_empty_reply_falls_back_instead_of_publishing_blank(monkeypatch):
    """接口「成功」但正文为空（思考占满额度）时，必须降级而不是塞一份空白简报。"""
    class _Empty:
        def create(self, **kwargs):
            msg = types.SimpleNamespace(content="   ")
            usage = types.SimpleNamespace(prompt_tokens=5, completion_tokens=0)
            return types.SimpleNamespace(choices=[types.SimpleNamespace(message=msg)], usage=usage)

    client = types.SimpleNamespace(chat=types.SimpleNamespace(completions=_Empty()))
    monkeypatch.setattr(gateway, "OpenAI", lambda **kwargs: client)
    monkeypatch.setattr(gateway, "_CLIENTS", {})
    monkeypatch.setattr(gateway.registry, "active_model", lambda: dict(ROW))
    monkeypatch.setattr(gateway.config, "LOCAL_ONLY", False)

    res = gateway.chat("intel", [{"role": "user", "content": "写简报"}],
                       mock=lambda: "本地兜底稿")

    assert res.status == "fallback"
    assert res.text == "本地兜底稿"
    assert "空正文" in res.error


def test_cost_is_calculated_per_million_tokens(monkeypatch):
    """成本按「每百万 token」折算。写成每千会让账面贵 1000 倍，不会报错，只会在报表里错。"""
    sink: list[dict] = []
    _fake_openai(monkeypatch, sink)                      # 固定返回 10 输入 / 5 输出
    monkeypatch.setattr(gateway.registry, "active_model", lambda: dict(ROW))
    monkeypatch.setattr(gateway.config, "LOCAL_ONLY", False)

    res = gateway.chat("intel_brief", [{"role": "user", "content": "写简报"}])

    assert res.status == "ok"
    assert res.prompt_tokens == 10 and res.completion_tokens == 5
    expected = 10 / 1_000_000 * ROW["price_in"] + 5 / 1_000_000 * ROW["price_out"]
    assert res.cost_cny == pytest.approx(round(expected, 4))
