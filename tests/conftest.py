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

#: 测试库不读生产语料目录：网盘派生语料上千篇，每次跑测试都重建索引太慢，
#: 也会让「有依据的回答」这类断言随语料变化而漂移。这里自带最小固定夹具。
os.environ["CORPUS_DIR"] = str(TMP / "corpus")
_FIXTURE = TMP / "corpus" / "培训知识库"
_FIXTURE.mkdir(parents=True, exist_ok=True)
_FIXTURE_DOCS = {
    "IIQE 卷一复习指引.md": """# 第 1 页
IIQE 卷一考试怎么复习：先读考试大纲，再按章节做卷一精读攻略。
卷一考试复习要点：模拟试题每周至少两份，错题按章节回查讲义，考前一周只看错题本。
报名与考试安排以保监局及职业训练局现行公布为准。
""",
    "新人异议处理话术.md": """# 第 1 页
客戶說怕鎖太久、孩子日後買房要用錢，這是流動性顧慮，不是收益問題。
話術示範：先問「這筆錢最晚哪一年要用」，再把可能要動的錢拿出來，剩下的才談長期。
講解現金價值與部分提取時，保證與非保證利益要分開展示，不把演示當承諾。
""",
    "医疗险理赔文件清单.md": """# 第 1 页
理賠申請需備：理賠申請表、住院收據正本、診斷證明、出院小結及身份證明文件副本。
客戶本人一般毋須到港索償，原文件可寄交公司；高端醫療的直付安排以現行網絡醫院名單為準。
具體文件要求以保司正式理賠指引為準。
""",
}
for _name, _body in _FIXTURE_DOCS.items():
    (_FIXTURE / _name).write_text(_body, encoding="utf-8")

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
