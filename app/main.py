"""王炎 AI 工作站 · 服务入口。

启动顺序：建表 → 种子数据（含素材导入）→ 注册路由 → 挂静态资源。
任何一步失败都能定位到具体环节，而不是笼统的一个 500。
"""
from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

from app import config
from app.core.security import PermissionDenied
from app.db import init_db, is_seeded
from app.llm import registry
from app.routers import admin, auth, intel, kb, models, proposal, schedule, workbench
from app.routers.deps import domain_error_handler, permission_error_handler

WEB_DIR = Path(__file__).resolve().parent.parent / "web"


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    if not is_seeded():
        from app.seed import seed_all

        print("[boot] 首次启动，写入数据与素材索引…")
        info = seed_all()
        print(f"[boot] 完成：{info}")
    else:
        registry.seed_models()

    rt = config.runtime_profile()
    print(f"[boot] 运行模式：大模型={rt['llm']}（{rt.get('llm_name') or '未配置'}） 文档={rt['docs']}")
    print(f"[boot] 工作台：http://{config.HOST}:{config.PORT}/")
    yield


app = FastAPI(
    title="王炎 AI 工作站",
    version="1.0.0",
    description="培训知识库 · 保险方案制作 · 金融情报 · 日程任务",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.add_exception_handler(PermissionDenied, permission_error_handler)
app.add_exception_handler(ValueError, domain_error_handler)
app.add_exception_handler(PermissionError, domain_error_handler)

for r in (
    auth.router,
    workbench.router,
    kb.router,
    proposal.router,
    intel.router,
    schedule.router,
    models.router,
    admin.router,
):
    app.include_router(r)


@app.get("/api/health")
def health():
    return {"ok": True, "build": config.BUILD_ID, "runtime": config.runtime_profile()}


@app.get("/api/meta")
def meta():
    return {
        "product": "王炎 AI 工作站",
        "version": "1.0.0",
        "build": config.BUILD_ID,
        "tenant": "uhope",
        "runtime": config.runtime_profile(),
        "demo_accounts": [
            {"name": "王炎", "role": "总经理", "account": "wangyan", "password": "123456"},
            {"name": "何静", "role": "秘书", "account": "mishu", "password": "123456"},
            {"name": "张宇", "role": "顾问", "account": "zhangyu", "password": "123456"},
            {"name": "陈默", "role": "系统管理员", "account": "admin", "password": "123456"},
        ],
    }


if WEB_DIR.exists():
    app.mount("/", StaticFiles(directory=str(WEB_DIR), html=True), name="web")


def main() -> None:
    import uvicorn

    uvicorn.run("app.main:app", host=config.HOST, port=config.PORT, reload=False)


if __name__ == "__main__":
    main()
