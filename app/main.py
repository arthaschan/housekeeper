"""Zeto工作智能体 · 服务入口。

启动顺序：建表 → 种子数据（含素材导入）→ 注册路由 → 挂静态资源。
任何一步失败都能定位到具体环节，而不是笼统的一个 500。
"""
from __future__ import annotations

import os
from contextlib import asynccontextmanager, contextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from starlette.middleware.gzip import GZipMiddleware

from app import config, scheduler, webstatic
from app.core.security import PermissionDenied
from app.db import init_db, is_seeded
from app.llm import registry
from app.routers import admin, auth, calendar_feed, intel, kb, models, proposal, schedule, system, workbench
from app.routers.deps import domain_error_handler, permission_error_handler

WEB_DIR = Path(__file__).resolve().parent.parent / "web"

#: 模块导入时就把静态资源读进内存（此时执行上下文一定有效）。
#: 请求阶段不再碰文件系统，沙箱的文件代理失效也不会白屏。
STATIC_BYTES = webstatic.load(WEB_DIR)


@contextmanager
def _boot_lock():
    """多 worker 启动串行化：建表/种子/补账号/同步模型同一时刻只允许一个 worker 做，
    其余 worker 等它完成后直接看到已有数据。锁文件在 DATA_DIR 下（正式库与演示库各自独立）。"""
    lock_path = config.DATA_DIR / "boot.lock"
    try:
        import fcntl
    except ImportError:          # 非 POSIX 平台不抢锁
        yield
        return
    fh = open(lock_path, "a+")
    try:
        try:
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
        except OSError:
            pass
        yield
    finally:
        try:
            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
        except OSError:
            pass
        fh.close()


@asynccontextmanager
async def lifespan(app: FastAPI):
    with _boot_lock():
        init_db()
        if not is_seeded():
            from app.seed import seed_all

            print("[boot] 首次启动，写入数据与素材索引…")
            info = seed_all()
            print(f"[boot] 完成：{info}")
        else:
            registry.seed_models()

        # 已有数据库补齐后来新增的内置账号（例如助理账号 lingling），幂等。
        from app.seed import ensure_builtin_accounts
        new_accounts = ensure_builtin_accounts()
        if new_accounts:
            print(f"[boot] 已补齐内置账号：{', '.join(new_accounts)}")

        # 代码里新增的型号（比如后来的 Gemini）在已有数据库上也要出现，
        # 否则升级后界面上看不到新供应商，只能被告知「重装一遍」。
        added = registry.sync_models()
        if added:
            print(f"[boot] 模型清单已同步，新增：{', '.join(added)}")

    rt = config.runtime_profile()
    print(f"[boot] worker pid={os.getpid()} 运行模式：大模型={rt['llm']}（{rt.get('llm_name') or '未配置'}） 文档={rt['docs']}")
    print(f"[boot] 静态资源已驻内存：{STATIC_BYTES} 字节（{len(webstatic._CACHE)} 个文件）")
    from app.llm import gateway
    print(f"[boot] 模型网关：{gateway.warmup()}")
    print(f"[boot] 工作台：http://{config.HOST}:{config.PORT}/")
    if not config.NO_SCHEDULER:
        scheduler.start()
    yield
    scheduler.stop()


app = FastAPI(
    title="Zeto工作智能体",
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
# 知识库资料目录 JSON 6MB+，gzip 后约 400KB；PDF 等二进制类型不在压缩白名单里，不受影响
app.add_middleware(GZipMiddleware, minimum_size=1024, compresslevel=5)

app.add_exception_handler(PermissionDenied, permission_error_handler)
app.add_exception_handler(ValueError, domain_error_handler)
app.add_exception_handler(PermissionError, domain_error_handler)


async def _qa_busy_handler(request, exc):
    """问答排队已满/超时：HTTP 429 + 中文提示（前端直接把 detail 显示在对话气泡里）。"""
    from fastapi.responses import JSONResponse

    return JSONResponse(status_code=429, content={"detail": str(exc), "busy": True},
                        headers={"Retry-After": "5"})


from app.qa_gate import QaBusy  # noqa: E402

app.add_exception_handler(QaBusy, _qa_busy_handler)

for r in (
    auth.router,
    workbench.router,
    kb.router,
    proposal.router,
    intel.router,
    schedule.router,
    calendar_feed.router,
    models.router,
    admin.router,
    system.router,
):
    app.include_router(r)


@app.get("/api/health")
def health():
    return {"ok": True, "build": config.BUILD_ID, "runtime": config.runtime_profile()}


@app.get("/api/meta")
def meta():
    out = {
        "product": "Zeto工作智能体",
        "version": "1.0.0",
        "build": config.BUILD_ID,
        "tenant": "yunzhou",
        "demo": config.DEMO_MODE,
        "runtime": config.runtime_profile(),
        "demo_accounts": [
            {"name": "沈砚", "role": "总经理", "account": "shenyan", "password": "123456"},
            {"name": "许清", "role": "秘书", "account": "xuqing", "password": "123456"},
            {"name": "玲玲", "role": "秘书（助理）", "account": "lingling", "password": "123456"},
            {"name": "周予", "role": "业务", "account": "zhouyu", "password": "123456"},
            {"name": "顾行", "role": "系统管理员", "account": "admin", "password": "123456"},
        ],
        "demo_questions": [],
    }
    if config.DEMO_MODE:
        from app.demo_seed import demo_question_payload

        out["demo_questions"] = demo_question_payload()
    return out


# 演示系统挂在正式站点的 /demo 子路径下（云服务器安全组只放行 80/443 时的访问方式）。
# 必须放在兜底静态路由之前，否则 /demo 会被当成前端页面吃掉。
if config.DEMO_PROXY_TARGET:
    from app.demo_proxy import build_router as _demo_proxy_router

    app.include_router(_demo_proxy_router(config.DEMO_PROXY_TARGET))

if WEB_DIR.exists():
    # 兜底路由必须最后注册：精确的 /api/* 路由先匹配，这里只接页面与静态文件
    app.include_router(webstatic.build_router())


def main() -> None:
    import uvicorn

    uvicorn.run("app.main:app", host=config.HOST, port=config.PORT, reload=False)


if __name__ == "__main__":
    main()
