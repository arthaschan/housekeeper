"""演示系统挂在 /demo 子路径下的反代测试。"""
from __future__ import annotations

import httpx
import pytest
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, PlainTextResponse
from fastapi.testclient import TestClient

from app.demo_proxy import build_router


def _upstream() -> FastAPI:
    up = FastAPI()

    @up.get("/api/health")
    def health():
        return {"ok": True, "who": "demo"}

    @up.get("/")
    def index():
        return PlainTextResponse("<html>demo index</html>", media_type="text/html")

    @up.post("/api/echo")
    async def echo(request: Request):
        body = await request.json()
        return JSONResponse({"got": body, "token": request.headers.get("x-ws-token"), "q": str(request.url.query)})

    return up


def _client(up: FastAPI | None = None) -> TestClient:
    app = FastAPI()
    transport = httpx.ASGITransport(app=up or _upstream())
    app.include_router(build_router("http://demo.local", transport=transport))
    return TestClient(app)


def test_demo_root_redirects_to_trailing_slash():
    c = _client()
    r = c.get("/demo", follow_redirects=False)
    assert r.status_code == 307 and r.headers["location"] == "/demo/"


def test_demo_subpath_proxies_pages_and_api():
    c = _client()
    assert "demo index" in c.get("/demo/").text
    r = c.get("/demo/api/health")
    assert r.status_code == 200 and r.json() == {"ok": True, "who": "demo"}
    assert r.headers["content-type"].startswith("application/json")


def test_demo_proxy_forwards_method_body_headers_and_query():
    c = _client()
    r = c.post("/demo/api/echo?a=1", json={"q": "你好"}, headers={"X-WS-Token": "tok123"})
    assert r.status_code == 200
    assert r.json() == {"got": {"q": "你好"}, "token": "tok123", "q": "a=1"}


def test_demo_proxy_returns_502_when_upstream_is_down():
    def boom(request: Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    app = FastAPI()
    app.include_router(build_router("http://demo.local", transport=httpx.MockTransport(boom)))
    r = TestClient(app).get("/demo/api/health")
    assert r.status_code == 502 and "演示系统" in r.json()["detail"]


@pytest.mark.parametrize("flag,expect", [("", False), ("http://127.0.0.1:8080", True)])
def test_runtime_profile_reports_demo_proxy_flag(flag, expect):
    # 直接验证配置项语义：留空不挂，有值即挂
    from app import config

    old = config.DEMO_PROXY_TARGET
    try:
        config.DEMO_PROXY_TARGET = flag
        assert config.runtime_profile()["demo_proxy"] is expect
    finally:
        config.DEMO_PROXY_TARGET = old


def test_demo_mode_uses_its_own_no_hit_message():
    from app import config
    from app.rag import answer

    old = config.DEMO_MODE
    try:
        config.DEMO_MODE = True
        assert "演示知识库" in answer._DEMO_NO_HIT["zh-hans"]
        assert "导入" not in answer._DEMO_NO_HIT["zh-hans"]
        config.DEMO_MODE = False
        assert "培训知识库" in answer._NO_HIT["zh-hans"]
    finally:
        config.DEMO_MODE = old


def test_demo_mode_refuses_to_boot_on_the_production_db_path():
    """硬性约定：演示模式必须使用自己的数据库目录，不能落在正式库 data/workstation.db 上。"""
    import os
    import subprocess
    import sys
    from pathlib import Path

    root = Path(__file__).resolve().parent.parent
    env = {k: v for k, v in os.environ.items() if k not in ("DATA_DIR", "DEMO_MODE")}
    env["DEMO_MODE"] = "1"
    r = subprocess.run(
        [sys.executable, "-c", "import app.config"],
        cwd=str(root), env=env, capture_output=True, text=True, timeout=60,
    )
    assert r.returncode != 0
    assert "不能共用正式库" in (r.stderr + r.stdout)

    # 独立的数据目录则可以正常启动
    env["DATA_DIR"] = str(root / ".pytest_tmp" / "demo-independent")
    r2 = subprocess.run(
        [sys.executable, "-c", "import app.config as c; print(c.DEMO_MODE, c.DB_PATH.name)"],
        cwd=str(root), env=env, capture_output=True, text=True, timeout=60,
    )
    assert r2.returncode == 0 and r2.stdout.strip() == "True workstation.db"
