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
    P.configure_storage(storage)
    print(f"项目数据库已就绪；导入 {counts['projects']} 个项目、{counts['tasks']} 个任务，跳过 {counts['skipped']} 个无效文件")
    yield
    storage.engine.dispose()


app = FastAPI(title="TravelGen 生成管线 API", version="0.3.0", lifespan=lifespan)
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])
app.include_router(api_router)

# 视频转存 assets/videos/ 静态挂载：真实模式 local_path 可直接被浏览器访问（/assets/videos/xxx.mp4）
os.makedirs(ASSET_ROOT, exist_ok=True)
app.mount("/assets", StaticFiles(directory=str(ASSET_ROOT), check_dir=False), name="assets")


if __name__ == "__main__":
    import uvicorn

    # 内存会话/任务缓存是单进程假设，workers 必须为 1（uvicorn 默认即 1）
    uvicorn.run("app.main:app", host="0.0.0.0", port=8000,
                reload=os.environ.get("TRAVELGEN_RELOAD") == "1")
