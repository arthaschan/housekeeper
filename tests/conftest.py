"""测试夹具：独立数据库 + 本地引擎（不产生任何外部调用）。"""
from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TMP = ROOT / ".pytest_tmp"
shutil.rmtree(TMP, ignore_errors=True)
TMP.mkdir(parents=True, exist_ok=True)

os.environ["DATA_DIR"] = str(TMP)
os.environ["APP_SECRET"] = "test-secret"
os.environ["LOCAL_ONLY"] = "1"
os.environ["NO_SCHEDULER"] = "1"

sys.path.insert(0, str(ROOT))

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app.main import app  # noqa: E402


@pytest.fixture(scope="session")
def client():
    with TestClient(app) as c:
        yield c


def login(client: TestClient, account: str) -> dict:
    r = client.post("/api/auth/login", json={
        "tenant": "yunzhou", "account": account, "password": "123456",
    })
    assert r.status_code == 200, r.text
    return {"X-WS-Token": r.json()["token"]}


@pytest.fixture(scope="session")
def h_shenyan(client):
    return login(client, "shenyan")


@pytest.fixture(scope="session")
def h_secretary(client):
    return login(client, "xuqing")


@pytest.fixture(scope="session")
def h_advisor(client):
    return login(client, "zhouyu")


@pytest.fixture(scope="session")
def h_admin(client):
    return login(client, "admin")
