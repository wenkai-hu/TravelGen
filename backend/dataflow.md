# TravelGen 后端数据流

一句话：`backend/main.py` 启动 uvicorn → 加载 `app.main:app` → lifespan 建表/注入存储 → 浏览器通过 `/api/*` 接口触发 → `api/routes`（门）→ `services/workflow`（编排）→ `pipeline`（执行）+ `domain`（记账）+ `db`（持久化）。

> 注意：`core / db / schemas / domain / services / api / pipeline` 这套分层是**项目自选的架构**，不是 FastAPI 规定的。FastAPI 只负责「app 对象 + 路由 + Pydantic 校验」。fastapi只在乎Fastapi()创建项目 接口 pydantic校验

---

## 一、启动数据流

分两个阶段：**模块导入（构建 app 对象）→ lifespan 启动钩子（真正跑起来之前）**。

```text
backend/main.py                       # 入口，唯一关键代码
  └─ uvicorn.run("app.main:app", port=8000)
       │  "app.main" = 模块路径，"app" = 模块里那个 FastAPI 变量名
       ▼
app/main.py（被导入，顶层代码执行）
  ├─ app = FastAPI(lifespan=...)           # 建应用对象
  ├─ app.include_router(api_router)        # 挂所有路由（api/router.py 汇总，前缀 /api）
  └─ app.mount("/assets", StaticFiles)     # 挂静态文件（视频/图片）
       │
       ▼
lifespan（服务器监听端口前执行）
  1. init_db()                             # 建表（users 等，已存在则跳过）
  2. storage = Library()                   # 建数据仓库
  3. interrupt_unfinished()                # 把上次没跑完的任务标「中断」
  4. reset_stale_image_analysis()          # 清理卡住的图片打标
  5. P.configure_storage(storage)          # ★ 把存储注入 domain 层全局 STORAGE
  6. yield                                 # ★ 到这里才开始监听 8000
  7. storage.engine.dispose()              # 关闭时释放连接
```

---

## 二、运行数据流（一次请求）

以 `POST /api/projects`（创建项目）为例：

```text
浏览器 POST /api/projects（body=创作参数，Authorization 头）
  │
  ▼
uvicorn → FastAPI 路由匹配 → api_router(prefix="/api") → routes/projects.py::create_project
  │
  ├─ ① 依赖 get_current_user 解析 Bearer token → username（失败 401）
  ├─ ② Pydantic GenerateRequest 校验请求体（字段/类型/范围，失败 422）
  │
  ▼
③ 处理函数体：await workflow._start_project(req, user)
  ├─ 校验 scene_type / resolution / video_model
  ├─ 新建 P.Project，status="planning_brief"，project.dump() 落库
  └─ start_plan_brief(project) → asyncio.create_task(_run_plan_brief)   ★ 后台协程
        └─ _run_plan_brief → runner.generate_brief(project)             ★ 真正调 LLM（pipeline）
  │
  ▼
④ 立即返回 {"project_id":"p_xxx","status":"planning_brief"}  （HTTP 202）
  │
  ▼
⑤ 前端轮询 GET /api/projects/{pid}，看 status/progress，等骨架生成完渲染卡片
```

---

## 三、合并总图（启动 + 运行）

```text
        backend/main.py
             │ uvicorn.run("app.main:app")
             ▼
   ┌─────────────────────────────────────────┐
   │ app/main.py                             │
   │   app = FastAPI(lifespan=...)            │
   │   app.include_router(api_router)         │
   │   app.mount("/assets", StaticFiles)      │
   │   lifespan: init_db → Library → 注入STORAGE │
   └─────────────────────────────────────────┘
             │ 监听 8000
             ▼
   浏览器请求 ──▶ api/routes（门：鉴权 + 校验 + 分发）
                  │
                  ▼
              services/workflow.py（编排：状态机、先后顺序、落盘、兜底）
                  │ 调
                  ├──▶ pipeline/*（执行：调 LLM/Seedance/FFmpeg）
                  └──▶ domain/project.py（记账：实体 + 存档 + 状态重算）
                            │
                            ▼
                        db/repository.py（MySQL 持久化）
```

---

## 四、关键运行时模式

1. **接口薄、服务厚、管线干活、domain 记账** —— 接口只做「解析请求→鉴权→校验→调 service→返回」，真正实现都在 service / pipeline / domain。
2. **生成类请求 = 「提交即返回 id + 后台 asyncio 协程 + 前端轮询」**：
   - 有 `task_id` / `project_id`：请求先返回 id，活还在后台跑。
   - `_run_*` 协程都带 `finally: project.dump()`：后台随时可能崩，落盘才不丢。
   - 启动时 `interrupt_unfinished`：上次进程死了，没跑完的任务标「中断」才能重试。
   - `main.py` 要求 `workers=1`：后台协程和内存缓存是单进程假设，多进程内存不共享。

---

## 五、分层职责速查

| 层       | 目录        | 职责                                                   |
| -------- | ----------- | ------------------------------------------------------ |
| 接口层   | `api/`      | 解析请求、鉴权、校验参数、调用服务、返回结果；保持薄   |
| 服务层   | `services/` | 状态机推进、后台协程编排、`try/finally` 落盘、异常兜底 |
| 领域层   | `domain/`   | `Project`/任务实体、加载、聚合与状态重算               |
| 管线层   | `pipeline/` | 模型调用、检索、分镜规划、音视频合成（执行）           |
| 数据层   | `db/`       | ORM 模型、引擎、`Library` 仓库                         |
| 基础设施 | `core/`     | 配置、常量、安全                                       |
