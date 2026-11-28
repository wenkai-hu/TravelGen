# -*- coding: utf-8 -*-
"""FastAPI 应用入口。

启动：cd backend && python main.py  （或 uvicorn app.main:app）
"""
from __future__ import annotations

import asyncio
import os
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

from .api import api_router
from .core.config import ASSET_ROOT, RESULTS_DIR
from .db.repository import Library
from .db.session import init_db
from .domain import project as P


@asynccontextmanager
async def lifespan(app: FastAPI):
    await init_db()  # 启动建表（users 等），表已存在则跳过

    storage = Library()
    counts = await asyncio.to_thread(storage.import_legacy, RESULTS_DIR)
    await asyncio.to_thread(storage.interrupt_unfinished)
    # 图片打标协程随进程结束而丢失，把卡住的 pending 标成 failed，让用户能点「重新分析」
    stale = await asyncio.to_thread(storage.reset_stale_image_analysis)
    P.configure_storage(storage)
    print(f"项目数据库已就绪；导入 {counts['projects']} 个项目、{counts['tasks']} 个任务，跳过 {counts['skipped']} 个无效文件")
    if stale:
        print(f"图片打标：{stale} 张中断的任务已标记为失败，可在素材库中重新分析")
    yield
    storage.engine.dispose()


# CORS 白名单：生产环境通过 TRAVELGEN_CORS_ORIGINS（逗号分隔）覆盖；默认只放行本站与本地开发。
_default_origins = "https://www.travelgen.cn,http://localhost:5173,http://127.0.0.1:5173"
_cors_origins = [o.strip() for o in os.environ.get("TRAVELGEN_CORS_ORIGINS", _default_origins).split(",") if o.strip()]

# 生产环境关闭自动文档（避免暴露接口结构）：TRAVELGEN_ENV=production 或 TRAVELGEN_HIDE_DOCS=1
_hide_docs = os.environ.get("TRAVELGEN_ENV") == "production" or os.environ.get("TRAVELGEN_HIDE_DOCS") == "1"

app = FastAPI(
    title="TravelGen 生成管线 API",
    version="0.3.0",
    lifespan=lifespan,
    docs_url=None if _hide_docs else "/docs",
    redoc_url=None,
    openapi_url=None if _hide_docs else "/openapi.json",
)
app.add_middleware(
    CORSMiddleware,
    allow_origins=_cors_origins,
    allow_methods=["*"],
    allow_headers=["*"],
    allow_credentials=False,  # 鉴权走 Authorization 头，不用 cookie，故不放开凭据
)
app.include_router(api_router)

# 视频转存 assets/videos/ 静态挂载：真实模式 local_path 可直接被浏览器访问（/assets/videos/xxx.mp4）
os.makedirs(ASSET_ROOT, exist_ok=True)
app.mount("/assets", StaticFiles(directory=str(ASSET_ROOT), check_dir=False), name="assets")


if __name__ == "__main__":
    import uvicorn

    # 内存会话/任务缓存是单进程假设，workers 必须为 1（uvicorn 默认即 1）
    uvicorn.run("app.main:app", host="0.0.0.0", port=8000,
                reload=os.environ.get("TRAVELGEN_RELOAD") == "1")
