# TravelGen 代码阅读与面试讲解指南

> 目标不是“把每个文件看过一遍”，而是达到入职后接手业务代码的基本能力：**能从页面操作定位到接口，能沿着接口追完状态、数据库和外部调用，能解释关键设计，并用测试验证自己的理解。**
>
> 本文按当前工作区代码整理。项目迭代较快，注释和旧文档可能滞后；遇到冲突时，以**当前代码、接口实际返回和测试**为准。

---

## 0. 怎么使用这份文档

不要只阅读。按下面的节奏执行：

1. 先读第 1～3 章，知道业务对象和目录分别是什么。
2. 按第 4～8 章追三条主链：创建项目、生成视频、Agent 对话。
3. 每追完一条链，合上书，自己画一次调用图。
4. 按第 9 章读测试，并完成第 10 章的实操练习。
5. 最后使用第 11 章做脱稿讲解；讲不出来的地方，就是下一轮阅读目标。

建议每轮 60～120 分钟。一次只解决一个问题，不要从第一个文件顺序读到最后一个文件。

### 最终验收标准

完成学习后，你应该能不看代码回答：

- 用户点击“开始创作”后，前端、后端、数据库分别发生了什么？
- 为什么创建项目返回 `202`，而不是等视频全部生成后返回 `200`？
- `Project`、`Task`、`Shot`、`Segment`、`Asset` 有什么区别？
- 项目重启后，哪些数据还在，哪些会丢失？
- 修改旁白或镜头后，为什么旧分镜、旧视频不能继续当作当前结果？
- Agent 与普通工作流有什么关系？模型能不能直接绕过状态机生成视频？
- 一个功能出问题时，你如何定位是前端、参数校验、状态守卫、模型调用还是文件处理问题？

---

## 1. 先懂业务，再读代码

### 1.1 一句话说明项目

TravelGen 把“城市、景点、主题、风格、时长”等创作需求，逐步转换成参考图、内容骨架、旁白、分镜、镜头视频和最终成片，并允许用户在关键阶段修改、确认和重做。

它不是一个简单的“调用一次大模型”的 Demo，核心其实是一个**带人工确认节点的、可持久化的分阶段工作流**。

### 1.2 主业务流程

```mermaid
flowchart LR
    A[填写需求] --> B[生成内容骨架]
    B --> C[用户确认骨架]
    C --> D[检索或上传参考图]
    D --> E[VLM 分析图片]
    E --> F[生成并确认旁白]
    F --> G[生成并编辑分镜]
    G --> H[选择音色和 BGM]
    H --> I[生成镜头视频]
    I --> J[FFmpeg 拼接与混音]
    J --> K[预览、下载、重新编辑]
```

这里有两个值得从一开始就记住的设计：

- **AI 产物不是直接一路到底**：骨架、参考图、文案、分镜、音色等阶段都允许用户介入。
- **修改上游会影响下游**：例如修改旁白后，旧分镜和旧视频可能已经不再匹配，必须失效或重新校验。

### 1.3 两条入口，一套核心能力

| 入口 | 前端 | 后端特点 | 阅读顺序 |
| --- | --- | --- | --- |
| 分阶段工作台 | `HomeView` → `BriefConfirmView` → `ReferenceSelectView` → `PlanConfirmView` → `StoryboardView` | 普通 REST API；用户通过页面和按钮推进 | 先读 |
| 对话式 Agent | `AgentView` + `agentSession.js` | SSE 事件流；模型通过受约束的工具推进同一项目流程 | 后读 |

Agent 不是另一套独立的视频生成系统。它主要复用 `workflow`、`pipeline` 和项目状态机，把“用户点按钮”扩展成“模型理解自然语言后调用工具”。

### 1.4 必须掌握的业务词汇

| 名词 | 在项目中的含义 | 重点代码 |
| --- | --- | --- |
| Project | 一次完整创作，保存需求、当前状态、各阶段产物及任务 ID | [domain/project.py](../backend/app/domain/project.py) |
| Brief / Planning | 内容骨架：大纲、镜头需求清单、视觉风格 | [pipeline/prompts.py](../backend/app/pipeline/prompts.py) |
| Reference | 用户选择的实景参考图及其 VLM 分析结果 | [pipeline/visual_rag.py](../backend/app/pipeline/visual_rag.py) |
| Copywriting | 带时间段落的旁白文案 | [pipeline/pipeline.py](../backend/app/pipeline/pipeline.py) |
| Scene | 分镜中的组织单元，内部包含多个 Shot | `project.storyboard["scenes"]` |
| Shot | 用户理解和编辑的镜头，包含画面、旁白、时长、参考图 | [pipeline/segment_planner.py](../backend/app/pipeline/segment_planner.py) |
| Segment | 一次模型生成和结果管理使用的视频片段 | [pipeline/segment_planner.py](../backend/app/pipeline/segment_planner.py) |
| Task | 一次异步生成或合成任务，保存请求快照、进度、结果和错误 | [domain/project.py](../backend/app/domain/project.py) |
| Asset | 已生成的文件素材记录；文件在磁盘，路径信息在数据库 | [db/models.py](../backend/app/db/models.py) |
| Render | 镜头拼接、音轨处理和最终成片版本 | [pipeline/composer.py](../backend/app/pipeline/composer.py) |
| AgentSession | Agent 对话历史快照，不等于 Project 本身 | [db/models.py](../backend/app/db/models.py) |

### 1.5 Shot 和 Segment：最容易混淆的概念

当前 `storyboard_version >= 4` 的主流程中：

- 一个 Shot 必须绑定一张参考图，同一张图可以复用于不同 Shot。
- 一个 Shot 通常对应一个 Segment。
- 单个 Shot 超过模型单次生成时长上限时，会拆成多个连续 Segment。
- 后续 Segment 可以通过 `previous_segment_id` 表达续写关系。
- 旧版 v3 项目还保留了“一个 Segment 包含多个 Shot”的兼容逻辑。

所以面试时不要笼统说“Shot 和 Segment 一样”。准确说法是：

> Shot 是面向用户的内容编辑单位，Segment 是面向模型调用、任务进度和文件管理的执行单位；当前版本通常一镜一段，超长镜头会拆成多个续写 Segment，同时兼容旧版多 Shot 分组。

先读 `split_shot_ms()`、`attach_segment_plan()` 和 `refresh_segment()`，再读相关测试，不必立刻研究旧版动态规划分组。

---

## 2. 建立项目地图

### 2.1 一次请求经过哪些层

```text
Vue 页面 / composable / store
        │
        ▼
front/src/api/index.js                 统一 fetch、鉴权头、错误处理、SSE 解析
        │  开发环境由 Vite 代理 /api 和 /assets
        ▼
FastAPI api/routes                     路由、依赖注入、请求校验、调用服务
        │
        ▼
services/workflow.py                   状态推进、后台协程、跨模块编排、落盘
        │
        ├── pipeline/*                 LLM/VLM/搜图/视频模型/FFmpeg
        ├── domain/project.py          Project、Task、结果合并、状态重算
        └── db/repository.py           MySQL 持久化、素材归档
                                           │
                                           ├── MySQL：业务 JSON 与索引字段
                                           └── assets/：图片、音频、视频文件
```

依赖方向可以简化记成：

```text
api → services → domain / pipeline → db / core
```

这套分层是项目自己选择的架构，不是 FastAPI 强制要求。FastAPI 本身主要提供应用对象、路由、依赖注入、请求响应处理和 Pydantic 集成。

### 2.2 前端目录怎么看

| 位置 | 职责 | 现在是否通读 |
| --- | --- | --- |
| [front/src/main.js](../front/src/main.js) | 创建 Vue 应用、安装 Router、挂载页面 | 读，只有几行 |
| [front/src/router/index.js](../front/src/router/index.js) | 页面 URL、登录守卫、Agent 历史页 | 读 |
| [front/src/api/index.js](../front/src/api/index.js) | 所有后端请求的统一入口 | 必读 |
| [front/src/views/](../front/src/views/) | 各业务页面 | 按当前链路选读 |
| [front/src/composables/](../front/src/composables/) | 草稿保存等可复用逻辑 | 创建项目时读 |
| [front/src/stores/agentSession.js](../front/src/stores/agentSession.js) | Agent 会话状态、SSE 事件处理、历史同步 | Agent 阶段必读 |
| [front/vite.config.js](../front/vite.config.js) | Vite 开发代理 | 读 |

不要先通读 `AgentView.vue` 和 `StoryboardView.vue`。它们包含大量模板和样式，先搜索函数名、API 调用和关键状态即可。

### 2.3 后端目录怎么看

| 优先级 | 位置 | 阅读目标 |
| --- | --- | --- |
| P0 | [backend/app/main.py](../backend/app/main.py)、[api/router.py](../backend/app/api/router.py) | 应用如何启动、路由如何挂载 |
| P0 | [api/routes/projects.py](../backend/app/api/routes/projects.py) | 项目创建、查询、草稿、删除、重试 |
| P0 | [services/workflow.py](../backend/app/services/workflow.py) | 后台任务和状态机如何推进 |
| P0 | [domain/project.py](../backend/app/domain/project.py) | 核心数据对象、存档、结果合并 |
| P0 | [db/models.py](../backend/app/db/models.py)、[db/repository.py](../backend/app/db/repository.py) | 数据到底存在哪里 |
| P1 | `api/routes/brief.py`、`references.py`、`storyboard.py`、`generation.py`、`render.py` | 按业务阶段逐条追 |
| P1 | [pipeline/pipeline.py](../backend/app/pipeline/pipeline.py) | 文本、分镜、视频生成如何编排 |
| P1 | [pipeline/segment_planner.py](../backend/app/pipeline/segment_planner.py) | Shot 如何变成 Segment |
| P2 | `visual_rag.py`、`reference_search.py`、`vlm_client.py`、`image_index.py` | 实景检索和视觉增强 |
| P2 | `composer.py`、`media_catalog.py`、`voice_sample_pipeline.py` | 音频、BGM、FFmpeg 合成 |
| P2 | `agent/*` | 工作台理解后再读 |
| 暂缓 | `experiments/`、`survey/`、历史脚本和产物目录 | 不妨碍先理解线上主链 |

### 2.4 推荐的七轮阅读路线

| 轮次 | 主题 | 必须产出的笔记 |
| --- | --- | --- |
| 1 | 启动项目，走一遍当前环境能走通的流程 | 一张页面流转图，一张状态变化记录 |
| 2 | 前后端启动 + 创建项目 | 从按钮到数据库的完整调用链 |
| 3 | Project、Task、MySQL、登录鉴权 | 一张数据关系图，说明重启后的行为 |
| 4 | 文案、分镜、Segment 生成、最终合成 | 一张状态机图，说明 Shot/Segment |
| 5 | 上游修改、任务失效、版本与内容指纹 | 一张“修改什么会作废什么”表 |
| 6 | Agent 的 SSE、工具调用、状态摘要和确认闸门 | 一张 Agent 回合时序图 |
| 7 | 测试、视觉 RAG、模型客户端、FFmpeg | 三个技术难点的脱稿讲解 |

---

## 3. 入职读代码的方法：一条请求，四条流

### 3.1 不要“看文件”，要“追问题”

低效方式：

> 今天把 `workflow.py` 的 1200 行从头看完。

有效方式：

> 用户点击开始后，为什么接口能立即返回？骨架是谁生成的？如果模型失败，页面怎么知道？

带着问题读，只展开与问题有关的函数。读完能回答问题，就停止扩散。

### 3.2 每条主链同时追四种流

1. **控制流**：哪个函数调用哪个函数？在哪里 `await`？哪里启动后台任务？
2. **数据流**：请求字段如何转换？哪些字段进入 Project？最终返回哪些字段？
3. **状态流**：`status`、`progress`、`message` 在何处改变？非法状态在哪里被拒绝？
4. **副作用流**：何时写数据库、写文件、调用外部模型、产生费用？

如果只看控制流，经常会“知道调用了谁，却不知道业务为什么正确”。

### 3.3 读函数时问七个问题

```text
1. 输入是什么？可信吗？
2. 输出是什么？调用者用它做什么？
3. 修改了哪个对象或全局状态？
4. 是否有数据库、文件、网络、子进程等副作用？
5. 哪些操作是真正的异步等待，哪些只是普通同步代码？
6. 失败后返回错误、抛异常，还是写入 failed 状态？
7. 哪个测试能证明它的关键行为？
```

可以给每个重要函数写一张小卡片：

```text
函数：workflow._start_project
输入：GenerateRequest、username、可选草稿 Project
输出：project_id + planning_brief 状态
状态变化：draft/created → planning_brief
副作用：项目落库；启动骨架生成后台协程
不做什么：不等待骨架生成，不生成视频
失败路径：参数错误 400；后台模型失败由项目状态记录
相关测试：草稿启动、模型配置、骨架流程测试
```

### 3.4 VS Code 里最常用的动作

- `Ctrl + P`：按文件名跳转。
- `Ctrl + Shift + F`：全局搜索路由、函数名、状态字符串。
- `F12`：跳到定义。
- `Shift + F12`：查找引用，确认一个函数的所有调用者。
- `Ctrl + Shift + O`：查看当前文件符号，长文件尤其有用。
- `Alt + ←`：跳回之前的位置。

推荐搜索顺序：

```text
页面按钮函数 → api/index.js 中的请求路径 → 后端 @router 路径
→ 路由函数 → service 函数 → domain/pipeline → 测试
```

### 3.5 断点不要撒得到处都是

一次请求选 3～5 个关键断点即可：

- 前端发起请求前：确认 payload。
- 后端路由函数入口：确认 FastAPI 解析后的参数和当前用户。
- 后台协程入口：确认任务是否真的开始。
- `Project.dump()` 前后：确认状态与完整存档。
- 外部模型或 FFmpeg 调用前：确认最终输入。

同时打开浏览器开发者工具：

- Network 看请求方法、状态码、payload 和响应。
- `202` 不代表整个生成已经完成。
- SSE 请求在一段时间内保持打开是正常现象。
- Console 和后端终端日志要对照同一个 `project_id` / `task_id` 看。

---

## 4. 主链一：从启动应用到创建项目

### 4.1 启动链

前端入口只有几行：

```text
front/src/main.js
  → createApp(App)
  → use(router)
  → mount('#app')
```

后端要区分两个阶段：

```text
backend/main.py
  → uvicorn.run("app.main:app")

导入 backend/app/main.py
  → 创建 FastAPI app
  → 注册 CORS
  → include_router(api_router)
  → mount('/assets', StaticFiles)

服务器开始处理请求前，执行 lifespan
  → init_db()
  → 创建 Library 仓库
  → interrupt_unfinished()
  → reset_stale_image_analysis()
  → configure_storage(storage)
  → yield
```

重点阅读：

- [backend/app/main.py](../backend/app/main.py)
- [backend/app/api/router.py](../backend/app/api/router.py)
- [backend/app/db/session.py](../backend/app/db/session.py)
- [backend/app/domain/project.py](../backend/app/domain/project.py) 的 `configure_storage()`

你需要能解释：

- `app.main:app` 中两个 `app` 分别是什么。
- 模块导入和 `lifespan` 不是同一阶段。
- `include_router` 和 `mount` 分别解决什么问题。
- 为什么启动时要把上次未完成任务标成中断，而不是假装它们仍在运行。

### 4.2 创建工作台项目的真实链路

当前首页不是简单地直接调用 `POST /api/projects`。它先保存或创建草稿，再启动草稿：

```text
HomeView.onSubmit()
  │
  ├─ 组装 city/location/theme/scene_type/duration_s 等 payload
  ├─ inputDraft.flush()
  ├─ inputDraft.ensure()
  │    └─ 必要时 POST /api/project-drafts 创建草稿
  │
  ├─ startProjectDraft(draftId, payload)
  │    └─ POST /api/projects/{pid}/start
  │
  └─ 成功后跳转 /plan/{pid}/brief
```

对应代码：

1. [HomeView.vue](../front/src/views/HomeView.vue) 的 `onSubmit()`。
2. [useInputDraft.js](../front/src/composables/useInputDraft.js) 的 `ensure()`、`flush()`。
3. [front/src/api/index.js](../front/src/api/index.js) 的 `createProjectDraft()`、`startProjectDraft()`。
4. [projects.py](../backend/app/api/routes/projects.py) 的 `start_draft()`。
5. [workflow.py](../backend/app/services/workflow.py) 的 `_start_project()`。

草稿还有两个细节值得看：

- 输入变化后使用约 700ms 防抖，避免每敲一个字就请求后端。
- 本地 `localStorage` 和服务端草稿共同保证恢复能力，但服务端项目才是后续流程的权威状态。

### 4.3 FastAPI 路由函数里发生了什么

`start_draft()` 的签名包含：

- 路径参数 `pid`。
- Pydantic 请求模型 `GenerateRequest`。
- `Depends(get_current_user)` 注入的当前用户名。

`GenerateRequest` 定义了必填字段、默认值和约束，例如 `duration_s` 的范围。请求体不符合模型时，FastAPI 通常返回 `422`；请求格式合法但业务状态不允许时，项目代码更常返回 `400` 或 `409`。

鉴权链：

```text
Authorization: Bearer <token>
  → get_current_user
  → resolve_session(token)
  → 内存 SESSIONS 查 user_id
  → 数据库查 User
  → 返回 username
```

随后 `_owned_project(pid, user)` 还会检查项目归属。非本人项目统一按不存在处理，避免暴露其他用户项目是否存在。

### 4.4 `_start_project()` 是第一条必须吃透的服务函数

它主要做这些事：

1. 校验场景类型、画幅、视频模型等业务枚举。
2. 按模型能力调整分辨率。
3. `req.model_dump()` 把 Pydantic 模型转换为字典。
4. 规范化 `scene_type` 等字段。
5. 复用草稿 Project，或创建新 Project。
6. 设置 `status="planning_brief"` 并落库。
7. 调用 `start_plan_brief(project)` 启动后台协程。
8. 立即返回项目 ID 和当前状态。

关键理解：**HTTP 请求已经结束，但骨架生成仍在同一个后端进程的后台协程中继续。**

### 4.5 后台骨架生成和前端轮询

```text
start_plan_brief(project)
  → asyncio.create_task(_run_plan_brief(project))

_run_plan_brief
  → planning_brief
  → runner.generate_brief(project)
  → waiting_brief_confirm
  → finally: project.dump()
```

前端 `BriefConfirmView.load()` 请求 `GET /api/projects/{pid}/plan/brief`：

- 仍是 `planning_brief`：约 1.8 秒后继续查询。
- 已进入选图相关状态：停止轮询并跳页。
- 请求失败：按错误类型处理或稍后重试。

`BRIEF_JOBS` 用来避免同一项目重复启动多份骨架任务。这里体现了真实业务代码很重要的一点：**防重复不只靠前端禁用按钮，后端也要有保护。**

### 4.6 第一条链的自测

不打开代码，尝试补全：

```text
点击开始
→ __________（前端草稿处理）
→ POST __________
→ projects.__________
→ workflow.__________
→ Project.__________
→ Library.__________
→ asyncio.__________
→ runner.__________
→ 前端 GET __________ 轮询
```

如果不能完整回答，就沿调用链再走一遍，而不是继续读新模块。

---

## 5. 主链二：状态机、分镜、视频生成与合成

### 5.1 用状态串起所有接口

下面是 story 模式的主干，省略了部分失败和回退分支：

```mermaid
stateDiagram-v2
    [*] --> draft
    draft --> planning_brief: 启动草稿
    planning_brief --> waiting_brief_confirm: 骨架生成完成
    waiting_brief_confirm --> searching_references: 确认骨架
    searching_references --> waiting_reference_confirm: 候选图就绪
    waiting_reference_confirm --> analyzing_references: 确认参考图
    analyzing_references --> copywriting: VLM 分析完成
    copywriting --> waiting_confirm: 旁白生成完成
    waiting_confirm --> plan_confirmed: 确认旁白
    plan_confirmed --> storyboarding: 请求生成分镜
    storyboarding --> waiting_storyboard_confirm: 分镜生成完成
    waiting_storyboard_confirm --> generating: 音色/BGM 就绪并提交生成
    generating --> video_ready: 全部有效 Segment 完成
    video_ready --> composing: 请求最终合成
    composing --> completed: 成片完成
```

quick 模式会在参考图分析后进入快速分镜路径，跳过正常旁白和配音要求。

每个状态不要只背英文名，要同时记录：

| 状态 | 用户此刻看到什么 | 允许做什么 | 谁负责离开这个状态 |
| --- | --- | --- | --- |
| `planning_brief` | 正在生成骨架 | 等待、查看进度 | 后台 `_run_plan_brief` |
| `waiting_brief_confirm` | 可编辑骨架 | 保存或确认骨架 | 用户请求 |
| `waiting_reference_confirm` | 候选图 | 选图、上传、重新检索 | 用户确认 |
| `waiting_confirm` | 旁白文案 | 修改并确认 | 用户确认 |
| `waiting_storyboard_confirm` | 分镜或媒体选择 | 改镜头、选音色/BGM、生成 | 用户操作或任务重算 |
| `generating` | 镜头生成进度 | 查询、等待 | 后台任务 |
| `video_ready` | 全部有效镜头完成 | 合成或局部重做 | 用户请求 |
| `completed` | 最终成片 | 下载、混音、重新编辑 | 用户请求 |

### 5.2 状态守卫为什么重要

`_state_guard(project, allowed, op)` 在不允许的状态返回 `409 invalid_state`。

例如：

- 没有确认音色和 BGM，不能直接提交镜头生成。
- 最终合成必须包含全部 Segment，且结果仍然有效。
- 已有渲染任务运行时，不能重复提交同一个合成。
- 非 failed 项目不能随意调用“失败重试”。

这就是后端状态机的价值：即使用户绕过页面直接请求 API，也不能随意跳过业务步骤。

### 5.3 从确认旁白到分镜

重点阅读 [storyboard.py](../backend/app/api/routes/storyboard.py)：

`PUT /api/projects/{pid}/plan`：

- 解析并清洗用户确认后的文案。
- 更新 `plan_version` 和 `plan_id`。
- 清空旧分镜、旧镜头任务和旧成片状态。
- 进入 `plan_confirmed`。

`POST /api/projects/{pid}/storyboard`：

- 检查当前状态和可选的 `plan_id`。
- 设置 `storyboarding` 并落库。
- 后台执行 `workflow._run_storyboard()`。
- 立即返回 `202`。

`workflow._run_storyboard()`：

- 调用 `PipelineRunner.generate_storyboard()`。
- 使用 `segment_planner` 附加执行计划。
- 校验 Segment 计划。
- 成功后进入 `waiting_storyboard_confirm`。
- 失败时记录错误；重新规划失败还会尽量保留原有分镜和视频。

这里可以总结出一个通用模式：

```text
路由负责“现在能不能做”
service 负责“按什么顺序做、状态怎么变”
pipeline 负责“具体怎么生成”
domain 负责“结果如何保存和重新解释”
```

### 5.4 提交镜头生成任务

`POST /api/projects/{pid}/generate` 的关键步骤：

1. 校验项目状态、Storyboard、音色、BGM。
2. 解析要生成的 Segment，处理去重和续写依赖。
3. 检查是否已有相同 Segment 正在生成。
4. 创建 `SegmentTask`。
5. 把请求快照写入任务，包括 plan、storyboard、voice、reference 等版本信息。
6. 把 task ID 加入 `project.segment_tasks`。
7. 先落库，再启动 `_run_segment_task()`。
8. 返回 `task_id`，前端后续查询任务或项目状态。

“请求快照”很重要：异步任务运行期间，用户可能继续修改内容。任务必须记得自己启动时使用了什么，而不是把新输入和旧结果混在一起。

### 5.5 结果不是简单取“最后一次任务”

重点读 [domain/project.py](../backend/app/domain/project.py)：

- `active_segment_ids()`：哪些 Segment 正在生成。
- `merge_segment_results()`：从历史任务中合并最新终态结果，并标记失效结果。
- `voice_reference_matches()`：当前音色与生成时音色是否一致。
- `_result_matches_current_content()`：用 Prompt、旁白、参考图等内容指纹检查结果是否仍匹配。
- `recompute_project_status()`：根据当前有效结果重算项目状态。

这段代码体现的面试级问题是：

> 一个异步任务成功完成，不代表它的结果现在仍然可用。

例如任务生成到一半时，用户换了参考图或音色。旧任务最终也可能成功，但它的输入已经过期，因此需要版本号、哈希或显式 `stale` 状态来识别。

### 5.6 最终合成

`POST /api/projects/{pid}/render` 会再次检查：

- 所有 Segment 是否都有当前有效的完成结果。
- 是否存在正在运行的 RenderTask。
- 音色和 BGM 是否满足条件。

后台 `_run_render_task()` 使用 `asyncio.to_thread()` 调用同步的 FFmpeg 合成逻辑，并在合成前后检查音色、BGM 版本是否变化。最后生成新的成片版本，而不是把“某个任务成功”直接等同于“当前项目完成”。

---

## 6. 数据、持久化与异步：必须讲清楚的部分

### 6.1 Project 到底是 Python 对象还是数据库记录

两者都是，但要分清运行过程：

```text
内存中的 Project 对象
  │ dump()
  ▼
Project.to_dict(include_private=True)
  │ STORAGE.save_project(...)
  ▼
Library.save_project(...)
  ▼
MySQL projects 表：常用查询列 + 完整 data JSON

需要重新读取时
  │ load_project(pid)
  ├─ 先查内存 PROJECTS
  ├─ 未命中则读数据库
  └─ Project.from_dict(data) 并放回内存缓存
```

这是一种“关系数据库保存文档快照”的方案：

- 优点：Project 字段很多且持续演进，完整 JSON 容易保存和恢复。
- 代价：按 JSON 内部字段复杂查询、关联约束和局部更新不如完全规范化表方便。
- 当前实现还保留文件 JSON 回退，主要用于独立管线测试或未注入仓库的环境。

### 6.2 数据库和文件系统分别存什么

当前 ORM 模型包括：

- `users`、`invite_codes`
- `projects`、`tasks`
- `assets`、`voices`
- `agent_sessions`
- `library_images`

大体原则是：

| 内容 | 存储位置 |
| --- | --- |
| 用户、归属、状态、项目完整快照 | MySQL |
| 任务请求快照、进度、结果和错误 | MySQL |
| 素材相对路径 `storage_key`、类型、版本关联 | MySQL |
| 图片、音频、视频本体 | `assets/` 文件目录 |

浏览器需要媒体时拿到的是 `/assets/...` URL，而不是服务器本机绝对路径。`Project.to_dict(include_private=False)` 和任务查询接口会移除部分私有路径字段。

### 6.3 SQLAlchemy 的同步与异步部分

这个项目不是所有数据库访问都走同一种方式：

- 启动建表和登录用户查询使用异步 SQLAlchemy。
- `Library` 项目仓库使用同步 SQLAlchemy，并创建自己的同步引擎。
- 部分同步耗时操作通过 `asyncio.to_thread()` 包装。

阅读时要根据实际函数判断，不要因为项目是 FastAPI 就默认“所有 IO 都是异步”。

这也是可以诚实讨论的改进点：部分 `Project.dump()` 仍在 async 调用链中直接执行同步数据库操作，高并发下可能阻塞事件循环。改进方向是统一数据访问策略，或将同步仓库调用一致地移入线程，而不是只说“用了 async 所以性能很高”。

### 6.4 `async def` 不等于自动非阻塞

需要掌握三条：

- `await` 会在等待协程时让出事件循环。
- 普通同步网络、数据库、CPU 或 FFmpeg 操作写在 `async def` 里，仍然可能阻塞事件循环。
- 项目使用 `asyncio.to_thread()` 处理部分同步模型调用、VLM、下载/处理和 FFmpeg 工作。

参考分析阶段还使用：

- `asyncio.Semaphore(3)`：限制同时分析图片的数量。
- `asyncio.gather()`：并发等待多个图片分析。
- `asyncio.Lock()`：保护共享进度计数。

### 6.5 长任务为什么用“202 + 后台协程 + 轮询”

如果让 HTTP 请求一直等待多个模型和视频生成：

- 请求容易超时。
- 页面刷新后难以恢复。
- 无法稳定展示阶段进度。
- 用户无法把任务 ID 与历史结果关联起来。

当前方案把“提交任务”和“查询任务”分开：

```text
提交：返回 202 + project_id/task_id
执行：后台协程更新进度并持续落库
查询：前端定时 GET 项目或任务状态
结束：completed / video_ready / failed / waiting_...
```

但要注意当前边界：后台协程不是独立、持久的任务队列。进程退出后协程本身不会继续，启动时只会把遗留任务标为中断，之后按业务入口重试。

### 6.6 `try / except / finally` 分别解决什么

很多 `_run_*` 协程采用：

```text
try
    执行任务，更新状态
except
    记录 failed 和错误信息
finally
    保存任务和项目
```

后台任务已经没有原始 HTTP 请求可以直接接收异常，所以不能只靠 FastAPI 的 500 响应。错误需要写入任务或项目状态，供前端之后查询。

`finally` 的目的则是尽量保证成功和失败路径都留下最新存档。不过它不能解决进程被强制终止时“未来不再运行”的问题，所以还需要启动时的中断处理。

---

## 7. 主链三：Agent 对话是如何落地的

### 7.1 先分清两个 Agent 阶段

- 阶段①：还没有 Project，`loop.py` 通过对话和工具补齐创作参数。
- 项目阶段：已经有 Project，`conductor.py` 处理读状态、改卡、回退、重新检索、生成和合成等动作。

第一遍重点读项目阶段，暂时不要同时研究所有旧版分阶段 Agent endpoint。

### 7.2 一次 Agent 回合的完整链路

```text
AgentView / agentSession.sendAgentMessage()
  → front/api.streamAgentChat()
  → POST /api/agent/chat
  → routes/agent.py::agent_chat()
  → conductor.run_agent_chat()
       │
       ├─ state.resolve_step()：以服务端项目状态解析真实阶段
       ├─ state.build_digest()：构造精简项目摘要
       ├─ stream_chat_events()：调用支持工具调用的模型
       ├─ 模型返回 answer 或 tool_calls
       ├─ conductor 检查授权与业务约束
       ├─ tools_v2 执行确定性工具
       └─ yield thinking/tool/card/stage/done 等事件
  → routes/agent.py::_sse() 包装为 text/event-stream
  → front/api.streamSSE() 按空行切分并 JSON.parse
  → agentSession.handleEvent() 更新消息、卡片和 step
```

重点文件按此顺序读：

1. [front/src/stores/agentSession.js](../front/src/stores/agentSession.js) 的 `sendAgentMessage()`、`handleEvent()`。
2. [front/src/api/index.js](../front/src/api/index.js) 的 `streamSSE()`、`streamAgentChat()`。
3. [backend/app/api/routes/agent.py](../backend/app/api/routes/agent.py) 的 `agent_chat()`、`_sse()`。
4. [backend/app/agent/conductor.py](../backend/app/agent/conductor.py) 的 `run_agent_chat()`。
5. [backend/app/agent/state.py](../backend/app/agent/state.py)。
6. [backend/app/agent/tools_v2.py](../backend/app/agent/tools_v2.py)。

### 7.3 为什么同时存在 SSE 和轮询

它们解决不同问题：

| 通信方式 | 适合场景 | 本项目例子 |
| --- | --- | --- |
| SSE | 单次请求持续产生事件，用户希望立即看到过程 | 模型思考、回答、工具调用、卡片更新 |
| 轮询 | 任务持续很久，需要刷新页面后恢复，进度不必毫秒级 | 视频 Segment 生成、音色候选、最终合成 |

不要把它们解释成“一个高级、一个低级”。这是按交互和任务生命周期做的选择。

### 7.4 Agent 的关键不是“会聊天”，而是受约束地行动

`conductor.py` 中有四个重点：

1. **服务端状态优先**：前端 `step` 可能只是用户眼前停留的旧卡片，不能作为唯一事实。
2. **摘要而非全文重放**：`build_digest()` 提供数量、状态、阻塞原因等摘要，需要全文时再用 `read_state`。
3. **工具调用循环**：模型返回工具调用，后端执行并把结果回填，模型再决定下一步；`MAX_STEPS` 防止无限循环。
4. **耗时和付费动作确认闸门**：没有明确推进意图时，不直接执行生成或合成。

`tools_v2.py` 的设计原则也值得直接用于面试：

> 模型是编排者，不是不受约束的执行者。工具最终复用已有的状态机、修改函数和生成管线，避免自然语言路径与按钮路径产生两套业务语义。

### 7.5 一个具体例子

用户说：“把第三段旁白改温柔一点。”

理想链路是：

```text
模型决定 edit_copywriting
→ tools_v2 调用已有的文案应用逻辑
→ 更新 Project
→ 标记或清理受影响的下游产物
→ 返回 changed / invalidated / next 等信息
→ 发出 card_updated，必要时发出 stage 修正前端步骤
→ 工具结果回填模型
→ 模型生成最终说明
```

用户随后说“再合成”，系统不能盲目使用旧分镜和旧视频，而应根据真实项目状态发现缺少哪些中间产物，再决定重建分镜、重新生成或请求用户确认。

---

## 8. AI Pipeline、视觉增强和 FFmpeg 怎么读

### 8.1 文本与视频生成的主入口

`PipelineRunner` 是大文件，但第一遍只读这些入口：

- `generate_brief()`：只生成内容骨架。
- `generate_copywriting()`：根据需求和视觉信息生成旁白。
- `generate_storyboard()`：生成结构化分镜并附加 Segment 计划。
- `generate_segments()`：生成镜头视频。
- `_ask()` / `_ask_json()`：底层文本模型调用和 JSON 提取。

`model_client.py` 负责：

- 从本地配置加载不同 provider。
- 区分文本、Agent、VLM、视频、图片搜索、向量等角色。
- 发起 OpenAI 兼容模型调用。
- 处理重试和部分错误。
- 配置不可用时让上层选择 demo 或明确失败路径。

注意：provider 名叫 `kimi` 是项目配置中的角色名称，不应仅凭变量名推断底层实际服务商；要看配置和调用地址，但不要把真实 Key 写进笔记或简历。

### 8.2 大模型输出为什么不能直接当业务数据

推荐把这条链记住：

```text
Prompt 约束 JSON
→ 模型返回文本
→ 提取/解析 JSON
→ 清洗标题、旁白、时间等字段
→ 校验时长、镜头数量、风格和内容结构
→ 必要时修复或重试
→ 通过后才写入 Project
```

相关代码分散在：

- [pipeline/prompts.py](../backend/app/pipeline/prompts.py)：角色、输出结构和业务约束。
- [pipeline/pipeline.py](../backend/app/pipeline/pipeline.py)：模型编排、解析、修复和重试。
- [pipeline/validate.py](../backend/app/pipeline/validate.py)：结构与业务校验。

这是面试里“如何提高 LLM 输出稳定性”的具体答案，比只说“优化 Prompt”更完整。

### 8.3 视觉增强主链

第一遍只追下面这条：

```text
按 Shot 需求搜索或选择参考图
→ cache_candidate() 缓存图片并生成 asset 信息
→ VLM 分析图片，记录可见元素和观察结果
→ build_visual_profile() 构建地点视觉档案
→ grounding_for_prompt() 注入文案/分镜上下文
→ bind_storyboard_references() 绑定 Shot 与参考图
→ compile_segment_prompt/input() 形成视频模型实际输入
```

图片素材库还包含文本向量、图片向量、关键词和融合召回等逻辑，作为第二遍专题阅读，不要让它阻塞主流程。

### 8.4 FFmpeg 合成主链

先读 [pipeline/composer.py](../backend/app/pipeline/composer.py) 的三个入口：

- `compose_project()`：按时间轴组织镜头、处理音轨并生成版本化成片。
- `remix_render()`：复用已有成片和独立音轨调整音量，避免重新调用视频生成模型。
- `_run()`：真正执行 FFmpeg 子进程。

读这个模块时，重点不是背 FFmpeg 参数，而是理解：

- 视频生成与后期混音为什么分开。
- 为什么数据库路径和浏览器 URL 要分开。
- 为什么最终输出要版本化。
- 同步子进程为什么要放到线程中等待。

---

## 9. 把测试当成“可执行的业务说明书”

### 9.1 先读哪些测试

| 测试 | 能帮你理解什么 |
| --- | --- |
| [test_v1_visual_flow.py](../backend/tests/test_v1_visual_flow.py) | Shot/Segment、续写、参考图、失效、生成与视觉主流程 |
| [test_plan_reopen.py](../backend/tests/test_plan_reopen.py) | 回退只改状态，重新确认才作废下游 |
| [test_library_storage.py](../backend/tests/test_library_storage.py) | SQLite 内存库、恢复、跨用户隔离、素材归档、中断任务 |
| [test_agent_v2.py](../backend/tests/test_agent_v2.py) | 状态摘要、真实阶段、工具调用、授权闸门、SSE 事件 |
| [test_copywriting_parse.py](../backend/tests/test_copywriting_parse.py) | 模型输出并非永远符合理想格式 |
| [test_model_client.py](../backend/tests/test_model_client.py) | provider 配置加载 |
| [test_http_transport.py](../backend/tests/test_http_transport.py) | HTTP 传输与凭证处理 |

建议先读测试名，猜它要防什么事故，再看 Arrange / Act / Assert：

```text
Arrange：准备项目、用户、临时目录或 mock
Act：调用一个路由、工具或领域函数
Assert：检查返回值、状态、数据库和副作用
```

### 9.2 本地运行测试

在 PowerShell 中：

```powershell
cd backend
..\.venv\Scripts\python.exe -m unittest tests.test_plan_reopen -v
..\.venv\Scripts\python.exe -m unittest tests.test_agent_v2 -v
..\.venv\Scripts\python.exe -m unittest tests.test_v1_visual_flow -v
```

全量：

```powershell
..\.venv\Scripts\python.exe -m unittest discover -s tests -t . -v
```

`discover` 必须保留 `-t .`，让 `backend/` 成为导入顶层目录。

测试中的模型调用大多被 mock，SQLite 内存库替代 MySQL，因此：

- 测试通过说明被覆盖的业务逻辑符合预期。
- 不等于真实模型、真实网络和真实 FFmpeg 环境都已经验证。
- 简历中不要把单元测试数量说成“完整线上质量保证”。

### 9.3 用测试验证自己的阅读结论

例如读完 Agent 后，先预测：

- `"先不生成"` 是否算明确推进？
- `"继续生成"` 是否算明确推进？
- 前端 `step=8`，但服务端文案修改后分镜已失效，真实阶段应是多少？

再读 `test_is_proceed()` 和 `test_resolve_step_uses_project_state_not_client_step()` 对照答案。这样比被动看十遍代码更容易形成长期记忆。

---

## 10. 必须动手完成的练习

### 练习 1：记录一次创建项目

打开浏览器 Network，记录：

| 请求 | 方法 | HTTP 状态 | 请求关键字段 | 响应关键字段 |
| --- | --- | --- | --- | --- |
| 创建/更新草稿 |  |  |  |  |
| 启动草稿 |  |  |  |  |
| 查询骨架 |  |  |  |  |

然后在后端记录同一项目的 `status` 变化。解释为什么页面跳转后仍在轮询。

### 练习 2：画 Project 数据生命周期

从一个实际项目的 API 返回中找出：

- 原始需求在哪个字段？
- 骨架在哪个字段？
- 参考图在哪个字段？
- 旁白在哪个字段？
- 分镜和 Segment 在哪个字段？
- 任务 ID 在哪些字段？
- 最终成片在哪个字段？

再到 `Project.__init__()` 和 `to_dict()` 对照，不需要一次理解每个字段，只解释主链字段。

### 练习 3：手算 Shot 拆分

在阅读函数结果之前，先预测以下时长会拆成怎样的 Segment：

```text
4s、14s、15s、16s、20s、30s、31s
```

再读 `split_shot_ms()` 和测试验证。重点观察：

- 每段为什么必须在允许范围内。
- 为什么最后一段过短时，需要从前一段借时长。
- `previous_segment_id` 如何形成续写关系。

### 练习 4：追踪一次“修改后失效”

选择一个已有镜头结果的项目，修改一个 Shot 的画面描述，记录：

- 哪个路由处理修改？
- 哪个 Segment 被标为 `stale`？
- 最终成片状态如何变化？
- `merge_segment_results()` 还会把旧结果视为可渲染结果吗？
- 修改时长与只修改描述的影响范围为什么不同？

### 练习 5：追一次 Agent 工具调用

使用不涉及真实付费的修改类请求，在 Network 或日志中观察：

```text
tool_call → tool_result → card_updated → done
```

回答：

- 工具参数是谁生成的？
- 工具真正执行的是哪个 Python 函数？
- 哪些卡片被标记失效？
- 为什么执行完工具后还要把结果回填给模型？

### 练习 6：主动制造三种错误

分别在安全、可恢复的环境里验证：

- 去掉或破坏 Bearer token：观察 `401`。
- 提交缺少必填字段或越界时长：观察 `422`。
- 在不允许的阶段请求生成或合成：观察 `409`。

然后定位每个错误是谁产生的。这个练习能显著提升面试时讲 FastAPI 的可信度。

### 练习 7：做一次五分钟脱稿讲解

不看文档，只拿一张白纸画出：

```text
Vue → API → FastAPI route → workflow
                         ├→ pipeline
                         └→ Project → repository → MySQL/assets
```

再补充后台任务、轮询和 Agent SSE。讲不清楚的箭头，就是下一轮要重读的代码。

---

## 11. 面试时怎么讲这个项目

### 11.1 90 秒项目介绍模板

下面讲的是项目事实，不代替你填写真实个人贡献：

> TravelGen 是一个 AI 文旅短视频创作原型。用户输入城市、景点、主题和风格后，系统分阶段生成内容骨架、检索并分析实景参考图、生成旁白和结构化分镜，再调用视频模型生成镜头，最后通过 FFmpeg 完成拼接和混音。前端使用 Vue 3，后端使用 FastAPI，项目和任务保存在 MySQL，媒体文件保存在本地资产目录。对于耗时生成，接口返回 202 和任务 ID，由后台协程推进、前端轮询状态；Agent 对话则通过 SSE 返回模型和工具事件。为了让流程可编辑，后端用状态机限制阶段跳转，并用版本号、内容哈希和 stale 标记识别失效结果。对话式 Agent 只负责选择受约束的工具，实际修改和生成仍复用确定性工作流。目前原型采用单进程和内存登录会话，后续主要改进方向是持久化任务队列、会话存储和更完整的外部服务集成测试。

练习目标是能根据面试官追问展开，而不是机械背完。

### 11.2 高频追问与回答抓手

| 面试问题 | 回答时至少覆盖 |
| --- | --- |
| FastAPI 在项目里负责什么？ | App、路由、Depends、Pydantic、响应；分层是项目自己的设计 |
| `Depends(get_current_user)` 是什么？ | 依赖注入；解析 token、查用户、失败 401；路由只拿 username |
| 400、401、404、409、422 怎么区分？ | 业务参数、未认证、资源不存在或不可见、状态/资源冲突、请求模型校验；按项目实际例子讲 |
| 为什么返回 202？ | 请求已接受但长任务未完成；返回 ID，后台执行，前端查询 |
| `async def` 就一定不阻塞吗？ | 不一定；同步 IO/CPU 仍会阻塞，项目部分使用 `to_thread` |
| 服务重启后任务怎么办？ | 协程不保留；启动时将未完成记录标中断；已完成产物保留，可重试 |
| 数据怎么存？ | MySQL 保存项目/任务 JSON 和索引字段；assets 保存媒体文件 |
| 为什么 Project 用 JSON？ | 原型阶段模式灵活、恢复完整；复杂查询和约束是代价 |
| Shot 和 Segment 有什么区别？ | 内容编辑单位 vs 模型执行单位；超长 Shot 拆续写 Segment |
| 修改旁白后如何避免旧视频误用？ | 清下游、版本号、音色哈希、Prompt/旁白/参考图指纹、stale |
| 为什么 Agent 还要状态机？ | 模型输出不稳定且工具有副作用；业务权限、顺序和确认必须由代码兜底 |
| Agent 如何避免上下文过长？ | 状态摘要、最近对话、按需 read_state，而非每轮重放全部卡片 |
| SSE 与轮询分别为什么使用？ | 连续事件流 vs 长任务可恢复查询 |
| 如何提高 LLM JSON 可靠性？ | Prompt、提取、清洗、结构/业务校验、修复/重试、失败落状态 |
| 测试是否覆盖真实模型？ | 主要是 mock + SQLite；真实 provider 集成仍需单独验证 |

### 11.3 可以主动讲的三个技术难点

#### 难点一：可编辑工作流不是简单 CRUD

重点讲“上游修改会改变下游结果的有效性”，再举修改 Shot、重新确认同一音色、超长镜头续写中的任意一个例子。

#### 难点二：异步任务完成不等于结果有效

讲请求快照、历史任务合并、音色哈希、内容指纹和状态重算。这个点比泛泛说“用了 asyncio”更能体现业务理解。

#### 难点三：Agent 的能力边界

讲 orchestrator-worker：模型决定调用什么，确定性代码决定能不能执行以及如何执行；耗时付费操作还需要明确用户意图。

### 11.4 简历描述的真实边界

使用 AI 辅助开发不是不能写项目，但必须做到：

- 不把没有做过的部署、并发量、用户量、准确率或性能提升写成事实。
- 不把本地原型包装成微服务、分布式、高可用生产系统。
- 简历上的每一项技术，都至少能回答“为什么用、代码在哪、失败怎么办、有什么替代方案”。
- 个人贡献按真实情况写；如果被问开发方式，可以说明使用 AI 辅助，并强调自己负责的需求、联调、排错和后续代码掌握情况。

项目描述可参考下面的技术事实，掌握后再按真实贡献调整：

```text
- 基于 Vue 3 与 FastAPI 构建分阶段文旅短视频创作流程，串联参考图、旁白、分镜、镜头生成和 FFmpeg 合成。
- 使用 202 异步任务、项目状态机与持久化快照支持进度查询、草稿恢复和失败重试。
- 通过 Shot/Segment 分层、版本号与内容指纹管理局部重生成及下游结果失效。
- 基于工具调用和 SSE 实现对话式 Agent，复用确定性工作流，并为耗时/付费操作增加确认约束。
- 使用 unittest、mock 与 SQLite 内存库覆盖项目恢复、跨用户隔离、分镜失效和 Agent 状态等核心逻辑。
```

不要为了显得高级而堆上自己无法展开的名词。一条能经受连续追问的项目经历，比十条技术栈罗列更有价值。

---

## 12. 读旧代码时要警惕“文档漂移”

当前仓库已经能看到一些典型的历史痕迹：

- [backend/README.md](../backend/README.md) 的部分目录说明仍写“五张表”，但 [db/models.py](../backend/app/db/models.py) 已经包含更多业务表。
- [front/src/api/index.js](../front/src/api/index.js) 顶部注释还提到旧的 `v1_router.py`，当前后端已经按路由、服务和领域层拆分。
- [agent-v2-development.md](agent-v2-development.md) 保留了“待评审”等开发阶段表述，但当前代码中已经存在统一 `conductor` 和跨阶段工具实现。
- 分镜模块同时存在 v3 兼容逻辑和 v4 当前逻辑，不能只读文件头一句说明就概括所有行为。

这不是需要马上掩盖的“丢脸问题”，而是很好的学习材料。入职后也经常会遇到：

> 文档描述的是设计时，注释描述的是上一次修改时，测试描述的是某些被保障的行为，代码才是当前实际执行路径。

正确做法是交叉验证，并在真正修改相关模块时顺手修正文档，而不是一开始进行全仓库大扫除。

---

## 13. 最后检查表

### 业务与架构

- [ ] 能用一句话说清项目解决什么问题。
- [ ] 能画出工作台主流程和 Agent 入口。
- [ ] 能解释 api、services、domain、pipeline、db 的职责。

### FastAPI 与前端

- [ ] 能从一个页面按钮追到 `api/index.js` 和具体后端路由。
- [ ] 能解释 Pydantic、Depends、APIRouter、lifespan。
- [ ] 能解释 Vue 页面中的 `ref/reactive/computed/watch/onMounted` 在当前链路里的用途。

### 数据与异步

- [ ] 能画出 Project 从内存对象到 MySQL JSON 再恢复的过程。
- [ ] 能解释 Task 请求快照和素材文件存储。
- [ ] 能解释 202、后台协程、轮询、SSE 的使用场景。
- [ ] 能说明单进程、内存会话和进程重启的边界。

### 核心业务

- [ ] 能解释 Shot、Segment、续写 Segment。
- [ ] 能解释至少两种下游失效场景。
- [ ] 能解释 `merge_segment_results()` 为什么不能简单取最后成功结果。
- [ ] 能解释 Agent 的真实阶段、状态摘要、工具循环和确认闸门。

### 验证与表达

- [ ] 至少运行过三个核心测试模块，并能解释其中一个用例。
- [ ] 至少完成一次浏览器 Network + 后端断点的联合追踪。
- [ ] 能做 90 秒项目介绍和 5 分钟架构讲解。
- [ ] 对简历上的每个技术点，都能指出对应代码和测试。

达到这个程度，就不需要假装“每行代码都是自己亲手写的”。你可以更自信地说：**这个项目我能读懂主链、解释关键取舍、定位问题，并在现有结构上继续开发和验证。** 这才是面试官真正想确认的能力。
