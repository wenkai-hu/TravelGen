# TravelGen 后端分层

一句话：`app.py` 只接线，路由收请求，`pipeline/` 干活，`db/` 管存储。业务逻辑没有独立住处，目前住在路由文件的 `_run_*` 函数里。

## 调用关系

```
浏览器
  │
app.py                              ← 总装车间：只接线，61 行
  │
  ├── db/auth.py                    ← 注册/登录 + 验身份
  ├── v1_router.py                  ← 主流程接口，1233 行（也兼业务层）
  └── library_router.py             ← 项目库/素材库接口，150 行
          │
          ├── schemas.py            ← 请求体长什么样（校验）
          ├── projects.py           ← 项目/任务对象 + 内存缓存 + 旧 JSON 兼容
          │
          ├── pipeline/*            ← 外部服务封装 + 业务逻辑，14 个文件平铺
          │     ├── ark_client / vlm_client / model_client
          │     │   reference_search / media_catalog   ← 调外部 API
          │     ├── pipeline.py(857行) / composer
          │     │   segment_planner                    ← 业务流程和算法
          │     └── validate / media_qc                ← 校验和检查
          │
          └── db/library.py         ← 数据库读写 + 文件归档 + 权限过滤
```

`library_router.py` 用 `import v1_router as workflow` 反向调用主流程里的函数 —— 说明 v1_router 同时承担"对外接口"和"给别人调用的工具库"两个角色。

## 和常见分层的对照

| 常见层 | 在这里 | 状态 |
|---|---|---|
| 接口层（router） | v1_router、library_router | 有 |
| 请求校验（schema） | schemas.py | 有，但部分模型内联在路由里 |
| 业务层（service） | **没有独立文件**，散在 `_run_plan`、`_run_segment_task` 等函数中 | 缺 |
| 数据访问层（repository） | db/library.py | 有 |
| 外部服务适配层（client） | pipeline/ark_client.py 等 | 有 |
| 领域模型（domain） | projects.py | 有，但掺了存储和全局缓存 |

`pipeline/` 目前平铺，里面混着三种东西：调外部 API 的客户端、业务/算法、工具函数。

## 部署时要注意

[projects.py](projects.py) 的 `PROJECTS` / `VOICE_TASKS` / `SEGMENT_TASKS` / `RENDER_TASKS` 是模块级全局字典，所以 [app.py](app.py) 要求 `workers = 1`：多进程内存不共享，重启会丢任务进度。
