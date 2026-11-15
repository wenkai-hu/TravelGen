# -*- coding: utf-8 -*-
"""
启动：
  pip install -r requirements.txt
  cd backend && python app.py            # http://127.0.0.1:8000
  TRAVELGEN_RELOAD=1 python app.py       # 开发模式：改后端 .py 自动重载（生产不要开）
  TRAVELGEN_MOCK=1 python app.py         # 强制 demo 模式（回放 Phase 3 成果）

行为：
  - Project 分阶段（/api/*）：创建项目 → 方案确认 → 动态 Segment → 参考音色生成原生音视频 → 可选 BGM 混音（v1_router.py）
  - 项目/任务状态存 MySQL（db/library.py），媒体文件存 assets/（DB 只记 storage_key）
  - 有 experiments/config.json（kimi key）→ 真实模式（kimi-k2.6）
  - 无 config.json 或 TRAVELGEN_MOCK=1 → demo 模式，无需任何 key
  - 交互文档：http://127.0.0.1:8000/docs
"""
import asyncio, os
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

from v1_router import router as v1_router
from db.auth import router as auth_router
from db.database import init_db
from library_router import router as library_router


@asynccontextmanager
async def lifespan(app: FastAPI):
    await init_db()   # 启动建表（users 等），表已存在则跳过
    from pathlib import Path
    import projects
    from db.library import Library
    storage = Library()
    counts = await asyncio.to_thread(storage.import_legacy, Path(projects.RESULTS_DIR))
    await asyncio.to_thread(storage.interrupt_unfinished)
    projects.configure_storage(storage)
    print(f"项目数据库已就绪；导入 {counts['projects']} 个项目、{counts['tasks']} 个任务，跳过 {counts['skipped']} 个无效文件")
    yield
    storage.engine.dispose()


app = FastAPI(title="TravelGen 生成管线 API", version="0.2.0", lifespan=lifespan)
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])
app.include_router(v1_router)
app.include_router(auth_router)
app.include_router(library_router)

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
# 视频转存 assets/videos/ 静态挂载：真实模式 local_path 可直接被浏览器访问（/assets/videos/xxx.mp4）
_assets_dir = os.path.join(REPO_ROOT, "assets")
os.makedirs(_assets_dir, exist_ok=True)
app.mount("/assets", StaticFiles(directory=_assets_dir, check_dir=False), name="assets")


if __name__ == "__main__":
    import uvicorn
    # 内存会话/任务缓存是单进程假设，workers 必须为 1（uvicorn 默认即 1）
    uvicorn.run("app:app", host="0.0.0.0", port=8000,
                reload=os.environ.get("TRAVELGEN_RELOAD") == "1")
