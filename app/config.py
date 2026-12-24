"""全局配置。

原则和上一套系统一致：**缺任何密钥都不能起不来**。
模型密钥只从数据库读取（管理员在界面里填），环境变量仅作为首次种子。
没有密钥时，各模块走确定性的本地引擎，功能可用、结果可解释。
"""
from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")


def _env(key: str, default: str = "") -> str:
    v = os.getenv(key)
    return v.strip() if v and v.strip() else default


def _flag(key: str, default: bool = False) -> bool:
    return _env(key, "1" if default else "0").lower() in ("1", "true", "yes", "on")


APP_ENV = _env("APP_ENV", "dev")
APP_SECRET = _env("APP_SECRET", "shenyan-workstation-dev-secret")
HOST = _env("HOST", "127.0.0.1")
PORT = int(_env("PORT", "8030"))

#: 部署排障用：确认线上跑的是哪一版
BUILD_ID = _env("BUILD_ID", "2026-12-02-ws-v1")

#: 对外访问地址（如 https://ws.example.com）：手机日历订阅链接用它拼；留空则按请求 Host 自动推断
PUBLIC_BASE_URL = _env("PUBLIC_BASE_URL", "")

_DATA_DIR_ENV = _env("DATA_DIR", "")
DATA_DIR = Path(_DATA_DIR_ENV or "data")
if not DATA_DIR.is_absolute():
    DATA_DIR = ROOT / DATA_DIR
DATA_DIR.mkdir(parents=True, exist_ok=True)
DB_PATH = DATA_DIR / "workstation.db"

#: 素材目录：团队的培训资料、方案、情报原稿都放这里，导入时读它
CORPUS_DIR = Path(_env("CORPUS_DIR", "corpus"))
if not CORPUS_DIR.is_absolute():
    CORPUS_DIR = ROOT / CORPUS_DIR
CORPUS_DIR.mkdir(parents=True, exist_ok=True)

#: 演示系统：知识库只写入内置的演示问答（app/demo_seed.py），不导入正式知识库。
DEMO_MODE = _flag("DEMO_MODE", False)

#: 硬性约定（用户 2026-12-22 确认）：演示系统与正式系统的数据库彼此独立。
#: 演示模式必须显式指定自己的 DATA_DIR，不能走默认的 data/workstation.db，
#: 否则两个实例会读写同一个库，演示种子会污染正式知识库。
if DEMO_MODE and not _DATA_DIR_ENV:
    raise RuntimeError(
        "DEMO_MODE=1 不能共用正式库：必须显式设置独立的 DATA_DIR"
        "（线上演示实例为 /opt/zeto-demo/data）。"
    )

#: 正式站点把演示系统挂在 /demo 子路径时填演示实例的地址（如 http://127.0.0.1:8080）；留空不挂。
DEMO_PROXY_TARGET = _env("DEMO_PROXY_TARGET", "")

#: 强制本地引擎（不产生任何外部调用与费用），用于演示与测试
LOCAL_ONLY = _flag("LOCAL_ONLY", False)

#: 关掉每日定时出稿。测试里必须关：后台线程会往测试库写数据，污染断言。
NO_SCHEDULER = _flag("NO_SCHEDULER", False)

#: 问答并发保护（每个 worker 进程内独立计数；全站总并发 ≈ worker 数 × QA_MAX_CONCURRENT）。
#: 问答同步调用大模型要 3–6 秒，单放在专用线程池里跑，排队不占默认线程池，
#: 避免「同时提问的人一多，所有接口一起排队」。
QA_MAX_CONCURRENT = int(_env("QA_MAX_CONCURRENT", "6") or 6)
QA_QUEUE_MAX = int(_env("QA_QUEUE_MAX", "40") or 40)
QA_QUEUE_TIMEOUT = float(_env("QA_QUEUE_TIMEOUT", "30") or 30)

EMBEDDING_DIM = int(_env("EMBEDDING_DIM", "512"))


def runtime_profile() -> dict:
    """给前端/健康检查的运行画像。模型配置从库里读，避免两处真相。"""
    from app.db import q1

    active = q1("SELECT name, provider, api_key, enabled FROM model_config WHERE is_default = 1 LIMIT 1")
    has_key = bool(active and active.get("api_key") and active.get("enabled"))
    kb_docs = 0
    try:
        from app.db import scalar
        kb_docs = scalar("SELECT COUNT(*) FROM document WHERE status != 'archived'", default=0)
    except Exception:  # noqa: BLE001
        pass
    return {
        "env": APP_ENV,
        "demo": DEMO_MODE,
        "demo_proxy": bool(DEMO_PROXY_TARGET),
        "local_only": LOCAL_ONLY,
        "llm": "real" if (has_key and not LOCAL_ONLY) else "local",
        "llm_name": (active or {}).get("name") or "",
        "provider": (active or {}).get("provider") or "",
        "docs": kb_docs,
        "db": str(DB_PATH),
    }
