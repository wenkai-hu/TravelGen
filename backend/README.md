# TravelGen 后端

输入城市/地点/主题 → 实景检索与 VLM → 文案确认 → Shot 分镜 → 动态 Segment → 选择统一参考音色与后期 BGM → Seedance 原生音视频 → 双版本成片。

详细设计见 [Seedance 原生音视频管线](../docs/Seedance_Native_Audio_Pipeline.md)。

## 目录结构（分层架构）

后端按企业级 FastAPI 的分层思路组织，依赖方向自上而下：`api → services → domain / pipeline → db / core`。

```text
backend/
├── main.py                    # 启动入口：uvicorn app.main:app
├── requirements.txt
├── tests/                     # 全部单元/集成测试（unittest，不联网、不依赖 MySQL）
│   ├── test_http_transport.py         # HTTP 传输层（curl/标准库双通道、密钥不入参数）
│   ├── test_library_storage.py        # 项目/素材/音色持久化（SQLite 内存库）
│   ├── test_voice_upload.py           # 上传音色转码/校验
│   ├── test_shot_reference.py         # 单镜参考图替换
│   ├── test_plan_reopen.py            # 方案回退
│   ├── test_copywriting_parse.py      # 文案 JSON 解析与清洗
│   ├── test_copywriting_style.py      # 旁白风格校验
│   ├── test_seedance_submit.py        # Seedance 提交节流
│   ├── test_voice_policy.py           # 音色版权/内容策略拒绝
│   ├── test_agent_media.py            # Agent 音色/配乐选择卡
│   ├── test_agent_narration.py        # Agent 解说兜底
│   ├── test_agent_references.py       # Agent 选图卡候选
│   ├── test_agent_v2.py               # Agent v2 编排（state/conductor/streaming）
│   ├── test_agent_gallery_fixes.py    # 图库模式检索与 VLM 瞬断重试
│   ├── test_session_history.py        # 会话历史列表
│   ├── test_model_client.py           # provider 配置加载
│   ├── test_visual_rag.py             # 视觉档案与检索
│   ├── test_v1_visual_flow.py         # v1 管线全流程（mock）
│   └── text_finetune/copy.md          # 旁白提示词案例
└── app/
    ├── main.py                # FastAPI 应用工厂、lifespan、CORS、静态挂载
    ├── core/                  # 配置 / 常量 / 安全（无业务依赖）
    │   ├── config.py          #   仓库路径、资源目录、DB 连接串（单一来源）
    │   ├── constants.py       #   业务枚举与上限
    │   └── security.py        #   密码哈希、会话令牌
    ├── db/                    # 数据访问层（SQLAlchemy）
    │   ├── base.py            #   DeclarativeBase
    │   ├── session.py         #   异步引擎 / 会话 / 建表
    │   ├── models.py          #   ORM 模型（5 张表）
    │   └── repository.py      #   Library：项目/任务/素材/音色的同步仓库
    ├── schemas/               # Pydantic 请求模型（按领域拆分）
    │   ├── project.py         #   GenerateRequest / ConfirmPlanRequest / ConfirmReferencesRequest
    │   ├── storyboard.py      #   StoryboardRequest / ShotPatch / SegmentPatch
    │   ├── generation.py      #   GenerateSegmentsRequest / Regenerate*
    │   ├── voice.py           #   VoiceCandidateRequest / VoiceSelectionRequest / MusicSelectionRequest
    │   ├── render.py          #   RenderRequest / RenderMixRequest
    │   └── library.py         #   NamePatch / DraftPatch / NewDraft
    ├── domain/                # 领域实体与聚合查询
    │   └── project.py         #   Project + VoiceTask/SegmentTask/RenderTask + 加载/合并/状态重算
    ├── services/              # 业务流程编排（后台协程）
    │   └── workflow.py        #   _run_* 后台协程、状态守卫、_start_project 等
    ├── api/                   # HTTP 接口层
    │   ├── deps.py            #   鉴权依赖 get_current_user
    │   ├── router.py          #   聚合路由（统一挂到 /api）
    │   └── routes/            #   按领域拆分的路由
    │       ├── auth.py        #   /api/auth/register|login
    │       ├── projects.py    #   项目创建/列表/草稿/启动/重命名/删除/重试
    │       ├── references.py  #   参考图候选/上传/确认
    │       ├── storyboard.py  #   方案确认/分镜/Shot/Segment 编辑
    │       ├── generation.py  #   批量生成/任务查询/单镜头重生成
    │       ├── voice.py       #   音色预设/自定义候选/音色确认
    │       ├── bgm.py         #   曲库/选曲建议/BGM 确认
    │       ├── render.py      #   合成/混音/成片状态
    │       ├── library.py     #   素材库：视频/音色/下载
    │       └── kb.py          #   知识库检索
    └── pipeline/              # 生成管线（检索、模型调用、分镜、合成）
        ├── model_client.py    #   OpenAI 兼容调用与 provider 配置加载
        ├── reference_search.py / visual_rag.py / vlm_client.py   # 实景检索与视觉理解
        ├── kb.py              #   文旅知识库检索
        ├── segment_planner.py / validate.py                      # 分镜校验与动态 Segment
        ├── pipeline.py        #   PipelineRunner：方案/分镜/镜头生成编排
        ├── media_catalog.py / voice_sample_pipeline.py           # 音色与 BGM
        ├── ark_client.py / composer.py                           # Seedance 提交与 FFmpeg 合成
        └── http_transport.py  #   curl/标准库双通道 HTTP（密钥不进进程参数）
```

## 分层职责

| 层 | 目录 | 职责 |
| --- | --- | --- |
| 接口层 | `api/` | 解析请求、校验参数、调用服务、返回结果；保持薄，不含业务逻辑 |
| 服务层 | `services/` | 状态机推进、后台协程、跨模块编排；`try/finally` 落盘保证重启不丢 |
| 领域层 | `domain/` | `Project`/任务实体、加载、聚合与状态重算 |
| 数据访问层 | `db/` | ORM 模型、引擎、`Library` 仓库 |
| 管线层 | `pipeline/` | 模型调用、检索、分镜规划、音视频合成（可独立测试） |
| 基础设施层 | `core/` | 配置、常量、安全 |

重构前 `v1_router.py` 单文件 1200+ 行，同时承担「接口 + 业务编排 + 工具函数」三个角色；`library_router.py` 反向 `import v1_router as workflow` 调用主流程函数。现在这些职责被拆到 `api/routes/`、`services/` 与 `domain/`，路由之间不再相互 import。

## 启动

```bash
pip install -r backend/requirements.txt
cd backend
python main.py
# 或 uvicorn app.main:app --host 0.0.0.0 --port 8000
```

- Swagger：<http://127.0.0.1:8000/docs>
- `TRAVELGEN_RELOAD=1` 开启开发模式热重载。
- `TRAVELGEN_MOCK=1` 强制本地演示模式（回放 Phase 3 成果）。
- 启动时自动建表，并把 `experiments/results/05_pipeline/` 中归属明确的旧 JSON 导入数据库；未完成的任务会标记为「中断」以便显式重试。

## 主要接口（按领域分组）

- 登录：`POST /api/auth/register`、`POST /api/auth/login`（Bearer token 鉴权）。
- 项目：`POST /api/projects`、`GET /api/projects`、`GET/PATCH/DELETE /api/projects/{pid}`、`POST /api/project-drafts`、`PATCH /api/projects/{pid}/draft`、`POST /api/projects/{pid}/start`、`POST /api/projects/{pid}/retry`。
- 参考图：`GET /api/projects/{pid}/references`、`POST /api/projects/{pid}/reference-uploads`、`POST /api/projects/{pid}/references/confirm`。
- 文案与分镜：`PUT /api/projects/{pid}/plan`、`POST /api/projects/{pid}/plan/reopen`（返回方案确认）、`POST /api/projects/{pid}/storyboard`、`POST /api/projects/{pid}/quick-storyboard`、`PUT /api/projects/{pid}/shots/{shot_id}`、`POST /api/projects/{pid}/shots/{shot_id}/reference-upload`（单镜头换参考图·本机上传）、`POST /api/projects/{pid}/shots/{shot_id}/reference-from-library`（单镜头换参考图·从图片素材库选）、`PUT /api/projects/{pid}/segments/{segment_id}`。
- 生成：`POST /api/projects/{pid}/generate`、`GET /api/tasks/{task_id}`、`POST /api/projects/{pid}/shots/{shot_id}/regenerate`、`POST /api/projects/{pid}/segments/{segment_id}/regenerate`。
- 音色：`GET /api/voice-presets`、`POST /api/projects/{pid}/voice-candidates`、`POST /api/projects/{pid}/voice-uploads`（上传自己的音色）、`PUT /api/projects/{pid}/voice`。
- Agent 音色/配乐卡：`GET /api/projects/{pid}/agent/media`（预设 + 我的音色 + 候选 + 当前选择，含试听地址）、`GET /api/projects/{pid}/agent/voice-candidates`（自定义音色生成进度轮询）。
- BGM：`GET /api/bgm`、`POST /api/projects/{pid}/bgm/recommendations`、`PUT /api/projects/{pid}/bgm`。
- 合成：`POST /api/projects/{pid}/render`、`POST /api/projects/{pid}/render/mix`、`GET /api/projects/{pid}/render/status`。
- 素材库：`GET /api/library/videos`、`GET /api/library/voices`、`PATCH/DELETE /api/library/voices/{vid}`、`GET /api/library/assets/{aid}/download`。
- 知识库：`GET /api/kb/search`。

接口契约与字段说明见 `docs/` 下的设计文档。

## 测试

全部测试都在 `tests/` 下，基于标准库 `unittest`：用 SQLite 内存库 + mock 模型调用，不依赖 MySQL、不需要 provider Key、不联网（依赖 FFmpeg 的上传音色用例在缺少 FFmpeg 时自动跳过）。

```bash
cd backend
..\.venv\Scripts\python.exe -m unittest discover -s tests -t . -v       # 全量（约 150 个用例）
..\.venv\Scripts\python.exe -m unittest tests.test_library_storage -v   # 单个模块
```

> 用 `discover` 时必须带 `-t .`（把 `backend/` 作为顶层目录），否则 `tests/` 里 `from app...` 的导入会失败。若 Windows 的 `%TEMP%` 不可写，用到临时目录的用例会报 `No usable temporary directory`，属于环境问题而非用例失败。

- `test_http_transport.py`：HTTP 传输层（curl/标准库双通道、密钥不进进程参数）。
- `test_library_storage.py`：项目/任务持久化、素材归档、跨用户隔离、音色复用、中断恢复、草稿启动等集成用例。
- `test_voice_upload.py`：上传自己的音色（转码、入库、截断、静音/格式/时长校验、跨用户隔离）。
- `test_shot_reference.py`：单镜参考图替换（本机上传 / 素材库选图）、非图片文件拒绝、镜头标脏、跨用户素材不可见。
- `test_plan_reopen.py`：从分镜/音色阶段退回方案确认，只回退状态，重新确认时才作废下游。
- `test_copywriting_style.py`：旁白文案风格校验（动作清单、镜头术语会被拦下）。
- `test_copywriting_parse.py`：文案模型直接返 JSON 时的解析、时间戳分配与清洗。
- `test_seedance_submit.py`：Seedance 提交节流、限流/敏感内容/永久错误分类、账号暂停。
- `test_voice_policy.py`：自定义音色被版权/内容策略拒绝时的提示与重试。
- `test_agent_media.py` / `test_agent_narration.py` / `test_agent_references.py`：Agent 音色卡、解说兜底、选图卡候选不截断、选图卡手动上传按镜头进卡。
- `test_agent_v2.py` / `test_session_history.py`：Agent v2 编排（state/conductor/streaming）与会话历史。
- `test_model_client.py` / `test_visual_rag.py` / `test_v1_visual_flow.py` / `test_agent_gallery_fixes.py`：provider 配置、视觉档案、v1 管线全流程、图库模式检索与 VLM 瞬断重试。

依赖真实 Key 与联网的一次性评测/冒烟脚本已移除；浏览器截图类验证脚本放在仓库根 `.test-tools/`（不入库）。

## 模式与落盘

| 阶段 | REAL | 无对应模型时 |
| --- | --- | --- |
| 图片搜索与视觉理解 | 百度千帆 + 豆包 VLM | 搜图/VLM 缺失时停止并说明错误 |
| 文案与分镜 | KIMI | 回放内置演示素材并按目标时长调整 |
| 自定义音色 | Seedance 生成视频后 FFmpeg 抽取 WAV | 复制一条真实预设 WAV 作为可试听候选 |
| 上传自己的音色 | FFmpeg 统一转成 32kHz 双声道 WAV（最长 15s） | 相同（不需要模型） |
| Shot | Seedance：一张实景图 + 一条连续镜头 + 原生音轨 | 生成带静音音轨的可合成占位视频 |
| 合成 | FFmpeg 原生音视频拼接与可选 BGM 混音 | 相同 |

- 项目与任务存 MySQL 的 `projects`、`tasks`；生成素材和用户音色存 `assets`、`voices`。数据库只记 `storage_key`，文件留在 `assets/`。
- 预设音色 `assets/media/voices/`，用户上传音色 `assets/media/voices/custom/uploads/{project_id}/{task_id}/`，BGM `assets/media/bgm/`，Seedance Segment `assets/videos/{project_id}/{segment_id}/`，最终成片 `assets/renders/{project_id}/v{version}/`。

模型 Key 配置：

```bash
cp experiments/config_example.json experiments/config.json
# 编辑 experiments/config.json：kimi / seedance / vlm / qianfan_image_search / embedding / db
```

## 已知边界

- “不得生成 BGM”依靠固定高优先级 Prompt，并保留原生音轨供人工试听；当前没有可靠的自动音乐分类器，`audio_qa.music_detection` 会明确返回 `not_available`。
- 最终拼接按 Shot 顺序硬切；同一 Shot 的超长续写接缝仍需试听和目视检查。
- 图片来源会保留并标记授权状态，正式发布前仍需人工复核。
- 登录会话为内存表，服务重启后需重新登录（单进程部署）。
