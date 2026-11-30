# TravelGen Agent v2 —— 交互改造开发文档

> 状态：待评审
> 目标：把当前「阶段①之后只能点卡片按钮」的流程，升级为**任意阶段都能自然语言对话、能改卡、能回退、能推进**的真正 agent。
> 边界：**卡片样式与既有逻辑尽量不动**（这是已经打磨好的部分），本次只新增 agent 的决策与行动能力。

---

## 0. 术语

| 词 | 含义 |
|---|---|
| 阶段 step | 前端 `stores/agentSession.js` 里的 `step`（1 整理参数 → 2 骨架 → 3 选图 → 4 文案 → 5 分镜 → 6 音色配乐 → 7 生成中 → 8 成片） |
| 卡片 card | 对话里渲染的可编辑结构化产物：参数卡 / 内容骨架卡 / 选图卡 / 文案卡 / 分镜卡 / 音色配乐卡 / 镜头结果卡 / 成片卡 |
| 编排者 orchestrator | 统一的 agent 循环，模型是决策者 |
| 执行者 worker | 现有确定性流水线（搜图 / VLM 分析 / 拆镜 / 生成 / 合成），模型不能绕过，只能触发 |
| 状态摘要 digest | 每轮注入给模型的项目当前状态压缩表示 |

---

## 1. 目标与范围

### 1.1 目标

1. **任意阶段可自由对话**：输入框在 `step >= 2` 之后不再禁用，模型能回答问题、读状态。
2. **自然语言改卡**：用户说「把第三段改温柔一点」「所有镜头改成黄昏」，模型产出结构化补丁 → 后端应用 → 重新出卡 + 高亮差异，给用户确认。
3. **自然语言回退**：用户说「回到选图重新选」「从文案开始重来」，模型触发回退并作废下游。
4. **自然语言推进**：用户说「继续 / 就这样生成」，模型触发当前阶段的确认动作（保留花钱动作的确认闸门）。
5. **可撤销、可解释、有建议**：每个 agent 动作可撤销；能解释「为什么这么改 / 为什么选这张图」；收尾给下一步建议。

### 1.2 明确不做什么（边界）

- **不改卡片视觉样式与既有交互**（骨架卡 / 分镜卡 / 选图卡 / 音色卡等模板保持原样，只在其上叠加高亮 / 撤销等非侵入能力）。
- **不重写流水线**：搜图、VLM、拆镜、逐镜头生成、合成、混音全部复用现有 `workflow` 协程与任务状态机。
- **不破坏现有「卡片按钮推进」路径**：保留每个阶段的 confirm 端点与按钮，作为兜底和精修入口。
- **不取消花钱/不可逆动作的确认**：生成镜头、合成成片仍需要明确确认，模型只能「提议」，不能擅自触发。
- **本阶段不做**：多模态指令、跨会话记忆、语音（列入 Phase 3）。

---

## 2. 现状分析（为什么不像 agent）

### 2.1 当前架构

```
阶段①（有 agent 感）
  前端 sendMessage → POST /api/agent/brief {messages, draft}
  → loop.py::run_brief_agent：ReAct 循环，工具 = kb_search / web_search / ask_user / complete_brief
  → 出参数卡 → 用户「确认并创建项目」

阶段②之后（退化为按钮驱动）
  每个阶段一个写死脚本的 endpoint：
    /agent/plan        → run_plan_agent        （出骨架卡）
    /agent/plan/confirm→ run_plan_confirm      （搜图出选图卡）
    /agent/references/confirm → run_reference_confirm（VLM+文案出文案卡）
    /agent/copywriting/confirm → run_copywriting_confirm（拆镜出分镜卡）
    /agent/storyboard/confirm  → run_storyboard_confirm（出音色卡）
    /agent/media/confirm       → run_media_confirm    （逐镜头生成）
    /agent/render              → run_render           （合成成片）
```

### 2.2 三个根因（代码实证）

1. **输入框在 `step >= 2` 被硬禁用**
   `front/src/views/AgentView.vue#L2474`：`:disabled="sending || step >= 2"`，占位符变成「当前步骤：确认上方的 XX」。项目一创建，用户就只能点按钮。

2. **只有阶段①有 ReAct 循环**
   `backend/app/agent/loop.py` 里 `_real()` 是真正的「调模型→调工具→回填→再调」闭环；阶段②之后的 `references.py` / `stages.py` 全是「解说一句 → 固定逻辑 → 出一张卡 → done」的脚本，模型没有决策权。

3. **阶段②之后模型没有任何「改卡/回退/推进」工具**
   变更能力其实已经写好（见下），但只被「确认按钮」调用，模型碰不到。

> **事故复盘（阶段 3 的「再找一下图」被 advance 吞掉）**：参考图没搜到时，用户说
> 「你再去找一下参考图」。模型先 `rollback_to(3)` 再 `advance()`，而阶段 3 的 advance
> 语义是「确认现有选图 → VLM 逐图理解 → 写文案」，于是只选了 1 张图就跳到文案，
> 用户失去补搜机会。
>
> 根因有两个：① 工具面里没有「重新搜图」这个动作，模型只能用 rollback + advance
> 拼出近似行为；② 推进闸门只挡阶段 6/7（生成/合成），阶段 3 的耗时动作（VLM + 写文案）
> 没有意图校验。修复：新增 `search_references`（只更新选图卡、不推进）；阶段 3 里用户
> 明确说「找图/换图」时 advance 自动改道补搜；推进闸门扩到阶段 2/3/4/6/7，没有明确
> 推进意图时不执行；选图不全时即使推进也会先说明哪些镜头没有图。
>
> **事故复盘 2（改完上游后「再合成」卡死、无法自主回退/重规划）**：用户改完旁白文案后
> 说「再合成」。改文案会把分镜/镜头/成片全部作废，但前端 step 还停在 8；conductor 又用
> 这个过期 step 判断阶段，`advance` 只回「当前阶段不可推进」；分镜为空时 `edit_storyboard`
> 直接 404，agent 既不会重建分镜，也没有「生成镜头/合成成片」的工具，只能反复 `read_state`。
>
> 根因：① 阶段来源错了——用前端 UI 现场（step）而不是项目真实状态；② 工具面缺「重做下游」
> 动作（重新拆分镜/生成镜头/合成成片），也缺「改上游作废了哪些下游」的反馈。
> 修复：新增 `state.resolve_step` 按 status + 项目数据解析真实阶段，advance 据此分发；
> 新增 `rebuild_storyboard` / `generate_segments` / `compose_video`；改卡工具返回
> `invalidated` / `next`；真实阶段变化时推 `stage` 事件纠正前端 step；换 BGM 会让旧成片
> 退出「已完成」，必须重新合成才能复用。

### 2.3 已经具备的资产（可复用，这是本次改造最省力的地方）

| 资产 | 位置 | 本次用途 |
|---|---|---|
| 变更原语 | `workflow.align_brief`、`stages._apply_copywriting` / `_apply_shot_patches` / `_apply_voice` / `_apply_bgm` | 直接被 `edit_*` 工具包装 |
| 作废下游 | `workflow._invalidate_render`、stale 标记、`plan_version` / `storyboard_version` 版本号 | 回退/改卡后正确失效 |
| 回退原语 | `storyboard.py::reopen_plan`、`create_storyboard(replan=True)` | 直接被 `rollback_to` 工具包装 |
| 状态机守卫 | `workflow._state_guard(project, allowed, op)` | 防止模型乱跳阶段 |
| 流式工具调用 | `model_client.stream_chat(provider, messages, tools)` | 编排者循环直接复用 |
| 卡片 payload | `_plan_payload` / `_copywriting_payload` / `_storyboard_payload` / `media_payload` / `public_segment_results` | 改卡后重新出卡、按需读取 |
| 事件流渲染 | 前端 `handleEvent` + 通用卡模板 | 新增事件类型即可，不动卡片模板 |
| 会话持久化 | `sessions` 表 + `agentSession.js` 模块级单例 | 常开对话的历史继续沿用 |

---

## 3. 目标架构

### 3.1 总览：orchestrator-worker（调度者-执行者）

```
用户任意一句话
        │
        ▼
统一入口 POST /api/agent/chat  (SSE)
        │
        ▼
状态摘要 builder（读后端项目 → 压缩成 digest）
        │
        ▼
编排者循环（复用 loop.py 的 ReAct 骨架，扩展到全阶段）
  ┌──────────────────────────────────────────────┐
  │ 模型拿到的：                                  │
  │  - 系统提示（安全规则 + 当前 digest）         │
  │  - 最近对话 + 本次用户消息                     │
  │  - 工具面（见 §5）                            │
  │ 模型决定的：answer / edit_* / rollback_to /   │
  │             advance / kb_search / ask_user     │
  └──────────────────────────────────────────────┘
        │ 工具执行 = 包装现有函数
        ▼
worker（现有确定性流水线，不可绕过）
        │
        ▼
事件流 → 前端重新出卡 / 高亮 diff / 更新 step
```

核心思想：**模型当「调度者」，现有流水线当「执行者」**。不是推倒重写，而是把阶段②之后那段「写死脚本」替换成「模型在受约束的工具面上做决策」。

### 3.2 一次对话回合的数据流

以「阶段④文案卡，用户说：把第三段改温柔一点」为例：

```
1. 前端 sendAgentMessage("把第三段改温柔一点") → POST /api/agent/chat {project_id, message}
2. 后端 load project → build_digest → 系统提示注入 digest（文案卡锁状态、段落数、当前 step）
3. 模型第一轮输出 tool_call: edit_copywriting({text: 新全文})
4. 后端执行 = stages._apply_copywriting(project, text)  （已有函数，含下游作废 + 版本号）
5. 重新读 copywriting_payload → 产出 card_updated 事件（含 diff：哪些段落变了）
6. 模型第二轮输出 narration：「第三段我改温柔了一点…」
7. 前端：把该卡标记为「AI 已修改」，高亮第三段，出现「采纳 / 撤销」；输入框仍可用
```

用户说「继续」：

```
模型 tool_call: advance()
后端执行 = run_copywriting_confirm 的逻辑（拆镜 → 出分镜卡，长任务走心跳进度）
```

---

## 4. 模型选型（Ark）

密钥与 base_url 见 `experiments/config.json`（**gitignore，不入库、不入本文档**）。Ark 已开通的可用模型里，与本次改造相关的：

| 角色 | 推荐模型（Ark id） | 备选 | 说明 |
|---|---|---|---|
| 编排者 / 主 agent | `deepseek-v4-pro-ga-260813` | `doubao-seed-2-1-pro-260628` | 强推理 + 函数调用，负责决策与改卡 |
| 意图路由（Phase 2 可选，见 §7） | `deepseek-v4-1-flash-economy-261017` | `doubao-seed-2-1-turbo-260628` | 便宜、快，先做轻量分类 |
| 文案/分镜文本生成 | 保持现状 `kimi` provider | 可迁 `doubao-seed-2-1-pro` | **尽量不动**，避免动到已打磨好的文案质量 |
| 视频生成 | 保持现状 `doubao-seedance-2-5-*` | — | 与前端 `pickedModel=seedance-2.5` 对齐 |
| 视觉/图片 | 保持现状 `vlm` / `seedream` / `embedding` | — | 不动 |

**落地方式**：在 `experiments/config.json` 的 `providers` 里新增一个 `agent` provider（base_url 用 Ark，model 用上表主模型），新增 `model_client.load_agent_config()` 读取它。现有 `load_config()`（kimi）继续用于管线文本，互不影响。

**上线前冒烟**：用现有 `stream_chat` 对 `agent` provider 发一次带 tools 的请求，确认 `tool_calls` 增量回传正常（Ark 的 deepseek/doubao 系列均支持 OpenAI 风格 function calling，但仍需实测一次）。

---

## 5. 工具面设计

### 5.1 工具总表 + 与现有函数的映射

| 工具 | 语义 | 包装的现有函数 | 安全级 |
|---|---|---|---|
| `kb_search(query)` | 查文旅知识库（本地，只覆盖十几个地标） | `tools._kb_hits` | 免费 |
| `web_search(query, top_k?)` | 联网核实地点/事实（kb 查不到时用） | `pipeline.web_search.search`：豆包搜索（Search Infinity）文搜文 | 每月 500 次免费额度；`TRAVELGEN_DISABLE_WEB_SEARCH=1` 可关。**不占用千帆额度**（千帆只作为搜实景图的回退后端，首选是豆包文搜图） |
| `ask_user(questions)` | 向用户提问（任意阶段） | 现有 ask_user | 免费 |
| `read_state()` | 读当前项目状态/卡片全文 | `build_digest` + 各 `*_payload` | 免费 |
| `edit_params(patch)` | 改创作参数 | `tools.merge_fields` + 前端参数卡回填 | 免费/可逆 |
| `edit_plan(outline/shots/style)` | 改内容骨架 | `workflow.align_brief` + 按影响范围作废下游 | 免费/可逆（改镜头会作废参考图及之后；只改大纲/风格保留参考图与文案） |
| `edit_copywriting(text)` | 改旁白文案 | `stages._apply_copywriting` | 免费/可逆（会作废分镜/镜头/成片） |
| `edit_storyboard(shots_patch)` | 改分镜 | `stages._apply_shot_patches` | 免费/可逆（分镜为空时提示先用 `rebuild_storyboard`） |
| `edit_media(voice_id/bgm_id/explicit_none)` | 改音色/配乐选择 | `stages._apply_voice` / `_apply_bgm` | 免费/可逆（换 BGM 会让旧成片退出「已完成」） |
| `search_references(shot_index?)` | 重新检索实景参考图（补搜缺图镜头 / 换一批），只更新选图卡、不推进 | `references.run_reference_search` → `workflow._run_reference_search(shot_indexes, merge)` | 耗时（搜图+VLM），但由用户主动要求 |
| `rebuild_storyboard()` | 按当前文案重新拆分镜（分镜为空/用户要求重做时），只出分镜卡 | `stages.run_copywriting_confirm` | 耗时（LLM 拆镜），用户主动要求 |
| `generate_segments()` | 按当前分镜 + 已选音色生成/重新生成全部镜头 | `stages.run_media_confirm` | **花钱/耗时 → 需确认** |
| `compose_video()` | 合成/重新合成最终成片 | `stages.run_render` | **花钱/耗时 → 需确认** |
| `rollback_to(stage)` | 回退到某阶段 | `reopen_plan` + 状态重设（见 §5.3） | 免费/可逆（作废下游） |
| `advance()` | 按**服务端解析出的真实阶段**推进当前阶段 | 各 confirm 逻辑（搜图/分析/拆镜/生成/合成） | **花钱/耗时 → 需确认** |

> `edit_*` 的返回值除了 `ok` 还会带 `stage` / `invalidated` / `next`：改卡会清空/作废下游，模型必须知道作废了哪些卡、下一步该调哪个工具，否则会误报「都改好了」。

### 5.2 各工具 schema 要点

所有工具用 JSON Schema（对齐现有 `tools.py` 风格，字段契约只存在 schema 里）：

- `edit_params`：参数同 `COMPLETE_BRIEF_SCHEMA` 的 properties，全部可选，只改传入字段。
- `edit_plan`：`{outline: [{index, title, content, duration_s}], shots: [{shot_index, subject, shot_size, time_of_day}], style: {tone, people}}`，与 `AgentPlanConfirmRequest` 对齐。
- `edit_copywriting`：`{text: string}`，全文（模型重写后整体提交，后端 `_apply_copywriting` 会重新 parse 段落）。
- `edit_storyboard`：`{shots: [{shot_id, prompt, narration, duration_s}]}`，与 `AgentStoryboardConfirmRequest` 对齐。
- `edit_media`：`{voice_id?, bgm_id?, explicit_none?}`，与 `AgentMediaConfirmRequest` 对齐。
- `search_references`：`{shot_index?: int}`，省略时只补搜没有候选图的镜头；重搜结果并入候选池（其它镜头已选候选保留），只重新输出选图卡，不推进阶段。
- `rebuild_storyboard` / `generate_segments` / `compose_video`：均无参。分别对应「重新拆分镜」「生成全部镜头」「合成成片」三个下游动作；分镜为空时先生成 `rebuild_storyboard`，镜头没齐不能 `compose_video`。
- `rollback_to`：`{stage: "brief"|"plan"|"references"|"copywriting"|"storyboard"|"media"}`。只回退/清理，不自动重跑；回退后再用 `advance` 或对应工具继续。
- `advance`：无参，**语义由服务端根据项目真实状态解析出的 stage 决定**（不是前端旧 step）：2 搜图 / 3 分析参考图 / 4 重新拆分镜 / 5 输出音色配乐卡 / 6 生成镜头 / 7-8 合成成片（8 需明确「重新合成」）。

### 5.3 安全分级与确认闸门

| 级别 | 动作 | 策略 |
|---|---|---|
| 免费 + 可逆 | 问答 / 读状态 / kb_search / ask_user / 改卡 / 回退 | 模型可直接执行；改卡后返回 `invalidated` / `next`，并**重新出卡 + 高亮 diff + 提供撤销**，不静默提交 |
| 用户主动要求（耗时） | `search_references()` / `rebuild_storyboard()` | 用户说「再找/重新搜/换图」才搜图；分镜作废或用户要求「重做/看看分镜」才重新拆分镜。两者都不会直接推进到花钱阶段 |
| 花钱 / 耗时 | `advance()` 触发的搜图（阶段 2）、VLM + 写文案（阶段 3）、重新拆分镜（阶段 4）、`generate_segments`、`compose_video`、阶段 7/8 的合成 | 只有用户明确授权（「继续 / 开始 / 确认 / 生成 / 合成 / 就这样」）才触发；否则模型只**提议**并让卡片按钮保持可用；阶段 8 必须明确说「重新合成」才重烧合成 |
| 不可逆成本 | 逐镜头生成、合成 | 永远走「提议 → 用户确认」，模型绝不擅自触发 |

实现上：阶段由 `state.resolve_step(project, client_step)` 解析（status → stage，`waiting_storyboard_confirm` 这类 5/6 都可能的状态再用项目数据与前端现场消解）。`advance`/`generate_segments`/`compose_video` 执行前检查推进意图，没有则先把「该怎么做」回填给模型（让它改调 `search_references` / `rebuild_storyboard` 或向用户确认），第二次仍硬推才返回 `{"proposed": true}` 结束本轮。任何改卡/回退让真实阶段变化时，都会推一条 `stage` 事件把前端 step 纠正回来。

---

## 6. 状态摘要与上下文管理（最大的真难点）

### 6.1 原则

- **不要每轮把整条会话 + 所有卡片全文重放**（分镜/文案可能几千 token，成本不可控）。
- 每轮注入**精简摘要**；模型要改/读某张卡时，通过 `read_state()` 或工具执行器**按需取全文**。
- 后端项目（`project.dump()` 落盘）是**权威状态**；前端 store 只是 UI 现场 + 会话历史。

### 6.2 `build_digest(project)` 返回结构

```json
{
  "stage": 4,
  "stage_label": "旁白文案",
  "client_step": 8,
  "status": "waiting_confirm",
  "params":  {"city": "杭州", "location": "西湖", "theme": "...", "duration_s": 60},
  "plan":     {"outline_count": 4, "shot_count": 8, "style_tone": "夜色靛蓝…"},
  "references": {"candidate_count": 8, "asset_count": 8, "confirmed": true, "missing_shots": []},
  "copywriting": {"paragraph_count": 4, "first_line": "【0-15s】…"},
  "storyboard": {"shot_count": 0, "segment_count": 0, "theme": ""},
  "media":    {"voice": "", "voice_ready": false, "bgm": "", "bgm_status": "none"},
  "segments": {"completed": 0, "failed": 0, "total": 0, "ready": false},
  "final_ready": false,
  "blockers": ["分镜为空（上游改动会让分镜作废），需要 rebuild_storyboard 重新拆分镜"]
}
```

`stage` 是服务端解析出的真实阶段，`client_step` 只作参考；`blockers` 直接告诉模型下一步该调哪个工具，避免它反复 `read_state` 猜状态。

### 6.3 按需读取

`read_state()` 工具内部按参数返回某张卡的完整 payload（复用 `_plan_payload` / `_copywriting_payload` / `_storyboard_payload` / `media_payload` / `public_segment_results`），模型只在要改/要看全文时才调，避免常驻大上下文。

### 6.4 与前端 source-of-truth 的迁移

- 现状：阶段①前端把 `visibleHistory()` 全量发给 `/agent/brief`。
- 改造后：统一 `/api/agent/chat` 只收 `{project_id, message}`（`project_id` 为空时是阶段①，走 brief 工具面）。
- 会话历史仍走 `sessions` 表；前端 store 仍负责 UI 现场与 `sessionStorage` 恢复，数据形状不变。

---

## 7. 意图路由策略

**主方案：单循环，不单独分类。** 模型在统一循环里自带全工具面，由系统提示约束安全规则（问答/改卡自由，花钱动作需授权）。优点：灵活、真正 agent；缺点：长工具面可能让弱模型分心、每轮略贵。

**Phase 2 优化（可选）：前置轻量路由。** 用便宜模型（`deepseek-v4-1-flash-economy` / `doubao-seed-2-1-turbo`）先做一次意图分类，命中 `answer` 就走「只答不问」，命中 `edit/rollback/advance` 才进完整编排循环。可省约一半 token，但对「改卡 + 顺带回答」这类混合意图要小心别截断。

建议：**先做单循环（Phase 0-1），跑顺后按成本数据决定要不要加路由（Phase 2）。**

---

## 8. 事件流扩展

复用现有事件类型（`thinking*` / `tool_call` / `tool_result` / `answer` / `narration` / `phase` / `progress` / `done` / `error`），新增：

| 事件 | 含义 | 前端行为 |
|---|---|---|
| `card_updated` | `{card, ...payload}` | 更新对应卡数据 + 标记下游失效 |
| `rollback` | `{to: stage}` | 更新 step、标记上游卡恢复/下游卡失效 |
| `stage` | `{step, status}`：服务端解析出的真实阶段（改卡/回退/开始时推送） | 直接更新前端 `step`，让输入框提示与卡片按钮回到真实阶段 |
| `search_references` 产出的 `references` | 重新检索后的选图卡 | 新卡替换旧卡，旧选图卡标「已失效」 |
| `intent` | `{intent, confidence}`（可选，调试用） | 不渲染或只在思考区展示 |
| `proposal` | `{action, reason}`（模型提议推进但未授权） | 渲染为一条带「执行」按钮的建议，而不是直接执行 |

新增 status（`done` 事件内）：`awaiting_confirm`（改卡后待采纳）、`rolled_back`、`proposed`。旧事件与旧卡片模板保持兼容，不影响历史会话回看。

---

## 9. 后端改动清单

新增模块（`backend/app/agent/`）：

| 文件 | 内容 |
|---|---|
| `state.py` | `resolve_step(project, client_step)`（status + 项目数据 → 真实阶段）、`build_digest(project, step)`（含 stage / blockers）、`read_card(project, kind)`（按需取全文） |
| `tools_v2.py` | 工具 schema + 执行器（`edit_*` / `rollback_to` / `advance` / `read_state` / `search_references` / `rebuild_storyboard` / `generate_segments` / `compose_video`），全部包装 §5.1 的现有函数；改卡返回 `invalidated` / `next` |
| `conductor.py` | 全阶段编排循环：`run_agent_chat(project, message, history)`；按 `resolve_step` 分发 advance，改卡后推 `stage` 事件纠正前端 step；`MAX_STEPS` 提到 12；长任务沿用 `_run_with_heartbeat` |
| `prompts.py` 增补 | 编排者系统提示：工作流上下游关系、作废后如何重做下游、安全规则 + digest 注入 |

改动现有：

| 文件 | 改动 |
|---|---|
| `model_client.py` | 加 `load_agent_config()`（读 `agent` provider） |
| `routes/agent.py` | 加 `POST /api/agent/chat`（SSE），统一入口；加 `POST /projects/{pid}/agent/references/search`（选图卡「重新找图/补搜缺图镜头」按钮，SSE，只更新选图卡）；旧 endpoint 保留作为按钮路径与兼容 |
| `loop.py` | 抽公共「流式工具循环」小函数，供 `conductor.py` 复用（避免复制粘贴） |

工具执行器对 `edit_*` / `rollback_to` 一律走现有 `_state_guard` + 版本号 + `_invalidate_render`，保证与按钮路径一致的状态机语义。

---

## 10. 前端改动清单（尽量不改卡片样式）

| 文件 | 改动 | 是否动卡片样式 |
|---|---|---|
| `stores/agentSession.js` | 加 `sendAgentMessage(text)`（统一走 `/api/agent/chat`）；处理 `card_updated` / `rollback` / `references` / `stage` / `proposal` 事件（`stage` 直接纠正前端 step）；重新找图按钮复用重新检索接口 | 否 |
| `views/AgentView.vue` | ① 输入框动态占位提示；② 新工具中文名、旧选图卡失效角标；③ 选图卡「补搜缺图镜头 / 重新找图」按钮 | **卡片内部模板不改**，只在其上叠加非侵入操作 |
| `api/index.js` | 加 `streamAgentChat`、`streamAgentReferenceSearch` | 否 |

关键约束：diff 高亮用「在现有卡外层套一个 wrapper + 类名」实现，不重写 `m.plan` / `m.copywriting` / `m.storyboard` 的渲染模板。

---

## 11. 分阶段实施计划

### Phase 0 —— 常开对话 + 状态摘要（1-2 天）
- 后端：`state.py`（digest + 按需读取）、`model_client.load_agent_config()`、`/api/agent/chat` 第一版（只支持 `read_state` / `kb_search` / `ask_user` / 纯回答）。
- 前端：取消输入框禁用，`sendAgentMessage`，处理 `answer`/`done`。
- **验收**：任意阶段输入框可打字，模型能就当前卡回答问题、能读状态；旧卡片按钮路径不受影响。

### Phase 1 —— 改卡 + 回退（2-4 天）
- 后端：`tools_v2.py` 的 `edit_*` / `rollback_to`，`conductor.py` 完整循环，`card_updated` / `rollback` 事件。
- 前端：diff 高亮 + 采纳/撤销 + checkpoint。
- **验收**：「改第三段」「所有镜头改黄昏」「回到选图」都能自然语言完成，改后重新出卡可确认可撤销，下游正确作废。

### Phase 2 —— 推进 + 建议 + 路由（2-3 天）
- 后端：`advance()` 确认闸门、`proposal` 事件、（可选）轻量意图路由。
- 前端：quick-action chips、「执行」按钮、长任务中仍可问答（pendingAction 语义扩展）。
- **验收**：「继续生成」能触发推进；未授权时模型只提议不执行；生成中仍能回答问题。

### Phase 3 —— 打磨（持续）
- 检查点/撤销时间线、跨会话偏好记忆、预算/耗时感知、多模态指令、语音。

---

## 12. 测试策略

| 层 | 内容 |
|---|---|
| 单元 | `tests/test_agent_v2.py`（state digest / resolve_step / streaming / 分辨率能力） |
| 集成 | `tests/test_agent_v2.py`（mock provider 注入固定 tool_call，验证：意图→动作、edit→重出卡、rollback→作废、advance 授权闸门） |
| 恢复链路 | `tests/test_agent_recovery.py`（前端 step 过期仍按真实阶段 advance；重新拆分镜 / 生成镜头 / 重新合成；换 BGM 作废旧成片） |
| 回归 | `tests/test_agent_reference_research.py` / `tests/test_plan_reopen.py` / `tests/test_copywriting_parse.py` / `tests/test_model_client.py` 等必须保持绿（统一入口：`python -m unittest discover -s tests -t .`） |
| 手工 | 用 Ark 真实 key 走一遍全流程（阶段①→成片→改文案→重做下游→重新合成），记录每轮 token 与耗时，作为是否加路由的决策数据 |

---

## 13. 风险与缓解

| 风险 | 缓解 |
|---|---|
| 上下文/成本失控 | 只注入 digest + 按需 `read_state`；Phase 2 可加便宜路由模型；记录每轮 token 做阈值告警 |
| 模型幻觉出错误补丁 / 乱跳阶段 | 工具参数 JSON Schema 校验 + 复用 `_state_guard` + 改卡后「采纳/撤销」而非直接生效 |
| 长任务阻塞对话 | 沿用异步 + `_run_with_heartbeat`；`pendingAction` 扩展为「任务跑着仍能回答其他问题」 |
| 花钱动作被误触发 | `advance()` 授权闸门 + 生成/合成永不自动触发 |
| 回归既有卡片流程 | 旧 endpoint 与按钮路径完整保留；统一入口与旧路径共用同一批 `_apply_*` 函数 |
| 模型函数调用兼容性 | 上线前对 Ark 做一次带 tools 的冒烟测试 |

---

## 14. 验收标准

1. 全程输入框可打字；任意阶段可问答、可读状态。
2. 「改卡 / 回退 / 推进」三类自然语言指令均可用，改后有 diff + 撤销，回退正确作废下游。
3. 花钱动作（生成镜头 / 合成）必须经用户确认，模型不会擅自触发。
4. 现有卡片样式与按钮路径无回归；历史会话可正常回看。
5. 单轮 token 有上限，成本可度量、可告警。

---

### 附：关键文件索引

- 前端会话态：`front/src/stores/agentSession.js`
- 前端视图：`front/src/views/AgentView.vue`
- 阶段①循环：`backend/app/agent/loop.py`
- 工具面：`backend/app/agent/tools.py`
- 阶段②-③：`backend/app/agent/references.py`
- 阶段④-⑥：`backend/app/agent/stages.py`
- 路由：`backend/app/api/routes/agent.py`
- 状态机/变更/回退原语：`backend/app/services/workflow.py`、`backend/app/api/routes/storyboard.py`
- 模型客户端：`backend/app/pipeline/model_client.py`
