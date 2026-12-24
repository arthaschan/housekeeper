"""系统页的只读信息：版本、运行环境、库体积、定时任务状态。

「系统」这一页以后会长出很多东西（角色权限、模型密钥、改密码、通知、备份），
所以这里刻意只做**读**：写操作仍然分散在各业务路由里，不在这堆一个万能接口。
"""
from __future__ import annotations

import platform
import sys
import time
from datetime import datetime

from fastapi import APIRouter, Depends

from app import config, scheduler
from app.core.security import User, require
from app.db import q1, scalar
from app.llm import registry
from app.routers.deps import current_user

router = APIRouter(prefix="/api/system", tags=["system"])

#: 进程启动时刻（模块导入时间足够近似，用于「已运行多久」）
_STARTED_AT = time.time()

_TABLES = (
    ("employee", "账号"),
    ("document", "资料"),
    ("chunk", "索引分段"),
    ("proposal", "方案"),
    ("intel_brief", "简报"),
    ("intel_item", "情报条目"),
    ("calendar_event", "日程"),
    ("llm_call_log", "AI 调用"),
)


def _db_size_mb() -> float:
    try:
        return round(config.DB_PATH.stat().st_size / 1024 / 1024, 2)
    except OSError:
        return 0.0


def _uptime_text(seconds: float) -> str:
    s = int(seconds)
    if s < 60:
        return f"{s} 秒"
    d, rem = divmod(s, 86400)
    h, rem = divmod(rem, 3600)
    m = rem // 60
    if d:
        return f"{d} 天 {h} 小时"
    if h:
        return f"{h} 小时 {m} 分"
    return f"{m} 分钟"


def _qa_gate_stats() -> dict:
    try:
        from app.qa_gate import get_gate

        return get_gate().stats()
    except Exception:  # noqa: BLE001
        return {}


@router.get("/info")
def info(user: User = Depends(current_user)):
    require(user, "admin.all")

    counts = []
    for table, label in _TABLES:
        try:
            counts.append({"label": label, "n": scalar(f"SELECT COUNT(*) FROM {table}", default=0)})
        except Exception:  # noqa: BLE001  表可能还没建（新装/裁剪）
            continue

    default = registry.default_row()
    running = scheduler.is_running()
    hour, minute = scheduler.DAILY_AT
    today = datetime.now().date().isoformat()
    brief = q1(
        "SELECT id, status, model, created_at FROM intel_brief "
        "WHERE tenant_id = ? AND brief_date = ? ORDER BY created_at DESC LIMIT 1",
        (user.tenant_id, today),
    )

    return {
        "product": "Zeto工作智能体",
        "version": "1.0.0",
        "build": config.BUILD_ID,
        "env": config.APP_ENV,
        "local_only": config.LOCAL_ONLY,
        "python": sys.version.split()[0],
        "platform": f"{platform.system()} {platform.release()}",
        "db_path": str(config.DB_PATH),
        "db_size_mb": _db_size_mb(),
        "counts": counts,
        "model": {
            "name": (default or {}).get("name") or "",
            "model_id": (default or {}).get("model_id") or "",
            "provider": (default or {}).get("provider") or "",
            "has_key": bool((default or {}).get("api_key")),
        },
        "scheduler": {
            "running": running,
            "at": f"{hour:02d}:{minute:02d}",
            "today_brief": (brief or {}).get("status") or "",
            "today_brief_at": (brief or {}).get("created_at") or "",
        },
        "qa_gate": _qa_gate_stats(),
        "uptime": _uptime_text(time.time() - _STARTED_AT),
    }
