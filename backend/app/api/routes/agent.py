# -*- coding: utf-8 -*-
"""Agent 对话接口：SSE 流式返回 agent 事件流。

- POST /api/agent/brief                          阶段①：自然语言需求 → 创作参数
- POST /api/projects/{pid}/agent/references       阶段②：骨架 → 检索实景图 → 输出选图卡
- POST /api/projects/{pid}/agent/references/confirm 阶段②-确认：分析参考图 → 生成文案
"""
from __future__ import annotations

import json

from fastapi import APIRouter, Depends
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from ...agent import (
    media_payload,
    public_voice_candidates,
    run_agent_chat,
    run_brief_agent,
    run_copywriting_agent,
    run_copywriting_confirm,
    run_media_confirm,
    run_plan_agent,
    run_plan_confirm,
    run_reference_confirm,
    run_reference_search,
    run_render,
    run_storyboard_confirm,
)
from ...pipeline import model_client
from ...services import workflow
from ..deps import get_current_user

router = APIRouter(tags=["agent"])


class AgentBriefRequest(BaseModel):
    messages: list[dict] = Field(default_factory=list)
    draft: dict = Field(default_factory=dict)


class AgentReferencesRequest(BaseModel):
    messages: list[dict] = Field(default_factory=list)


class AgentReferenceConfirmRequest(BaseModel):
    """selection: {"镜头序号": candidate_id} 或 {"镜头序号": [candidate_id, ...]}"""
    selection: dict = Field(default_factory=dict)


class AgentReferenceSearchRequest(BaseModel):
    """重新检索实景参考图：shot_index 省略时补搜缺图镜头（都有图则整份换一批）。"""
    shot_index: int | None = None


def _sse(events):
    """把 agent 事件生成器包成 SSE 响应体，异常也转成事件，末尾补 [DONE]。"""
    async def stream():
        try:
            async for event in events:
                yield f"data: {json.dumps(event, ensure_ascii=False)}\n\n"
        except Exception as exc:  # noqa: BLE001
            payload = json.dumps({"type": "error", "message": f"{type(exc).__name__}: {exc}"},
                                 ensure_ascii=False)
            yield f"data: {payload}\n\n"
            yield 'data: {"type": "done", "status": "failed"}\n\n'
        yield "data: [DONE]\n\n"

    return StreamingResponse(
        stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "Connection": "keep-alive",
                 "X-Accel-Buffering": "no"},
    )


@router.post("/agent/brief")
async def agent_brief(req: AgentBriefRequest, user: str = Depends(get_current_user)):
    """第一阶段：把自然语言需求整理成创作参数（GenerateRequest）。

    请求体带可见对话 messages 与已确认的部分参数 draft；后端跑 ReAct 循环并以
    text/event-stream 推送事件。事件格式见 app/agent/loop.py 顶部注释。
    """
    provider = model_client.load_config()
    return _sse(run_brief_agent(provider, req.messages, req.draft))


class AgentChatRequest(BaseModel):
    """统一编排入口：项目模式下任意阶段的一句话。"""
    project_id: str | None = None
    message: str = ""
    step: int = 1
    history: list[dict] = Field(default_factory=list)


@router.post("/agent/chat")
async def agent_chat(req: AgentChatRequest, user: str = Depends(get_current_user)):
    """统一 agent 入口：任意阶段都能自然语言对话（回答 / 改卡 / 回退 / 推进）。

    无 project_id 时回退到阶段①（自然语言 → 创作参数）。"""
    provider = model_client.load_agent_config()
    if not req.project_id:
        msgs = list(req.history) + [{"role": "user", "content": req.message}]
        return _sse(run_brief_agent(provider, msgs, {}))
    project = workflow._owned_project(req.project_id, user)
    return _sse(run_agent_chat(provider, project, req.message, req.step, req.history))


class AgentPlanConfirmRequest(BaseModel):
    """用户对内容骨架的修改（结构与 schemas.BriefPatch 对齐）。"""
    outline: list[dict] = Field(default_factory=list)
    shots: list[dict] = Field(default_factory=list)
    style: dict | None = None


@router.post("/projects/{pid}/agent/plan")
async def agent_plan(pid: str, req: AgentReferencesRequest,
                     user: str = Depends(get_current_user)):
    """第二阶段：生成内容骨架（大纲 / 镜头需求 / 风格卡），交给用户查看修改。"""
    project = workflow._owned_project(pid, user)
    provider = model_client.load_config()
    return _sse(run_plan_agent(project, provider))


@router.post("/projects/{pid}/agent/plan/confirm")
async def agent_plan_confirm(pid: str, req: AgentPlanConfirmRequest,
                             user: str = Depends(get_current_user)):
    """第二阶段确认：应用骨架修改 → 检索实景图 → 返回按镜头分组的候选图。"""
    project = workflow._owned_project(pid, user)
    workflow._state_guard(
        project,
        {"waiting_brief_confirm", "planning_brief", "waiting_reference_confirm",
         "searching_references", "failed"},
        "确认内容骨架",
    )
    provider = model_client.load_config()
    return _sse(run_plan_confirm(project, provider, req.model_dump()))


@router.post("/projects/{pid}/agent/references")
async def agent_references(pid: str, req: AgentReferencesRequest,
                           user: str = Depends(get_current_user)):
    """兼容入口：直接把已有候选图按镜头返回（不再跑骨架生成）。"""
    project = workflow._owned_project(pid, user)
    provider = model_client.load_config()

    async def events():
        async for event in run_plan_confirm(project, provider, {}):
            yield event

    return _sse(events())


@router.post("/projects/{pid}/agent/references/search")
async def agent_reference_search(pid: str, req: AgentReferenceSearchRequest,
                                 user: str = Depends(get_current_user)):
    """阶段③：重新检索实景参考图（补搜缺图镜头 / 换一批）。

    只更新选图卡、状态仍停在「待确认参考图」，绝不会因为「再找一下」推进到文案。
    选图卡上的「补搜缺图镜头 / 重新找图」按钮走这里；一句话的对话走 /api/agent/chat
    里的 search_references 工具，两条路径共用 references.run_reference_search。
    """
    project = workflow._owned_project(pid, user)
    provider = model_client.load_config()
    return _sse(run_reference_search(project, provider, req.shot_index))


@router.post("/projects/{pid}/agent/references/confirm")
async def agent_references_confirm(pid: str, req: AgentReferenceConfirmRequest,
                                   user: str = Depends(get_current_user)):
    """第二阶段确认：按用户选择的图片做 VLM 分析，并生成旁白文案。"""
    project = workflow._owned_project(pid, user)
    workflow._state_guard(
        project,
        {"waiting_reference_confirm", "searching_references", "analyzing_references",
         "waiting_brief_confirm", "failed"},
        "确认参考图",
    )
    provider = model_client.load_config()
    return _sse(run_reference_confirm(project, provider, req.selection))


class AgentCopywritingRequest(BaseModel):
    messages: list[dict] = Field(default_factory=list)


class AgentCopywritingConfirmRequest(BaseModel):
    text: str = ""


class AgentStoryboardConfirmRequest(BaseModel):
    shots: list[dict] = Field(default_factory=list)


class AgentMediaConfirmRequest(BaseModel):
    voice_id: str | None = None
    # 项目里生成的自定义音色候选：优先按任务解析，避免把内部 voice_id 当预设查
    candidate_task_id: str | None = None
    bgm_id: str | None = None
    explicit_none: bool = False


@router.post("/projects/{pid}/agent/copywriting")
async def agent_copywriting(pid: str, req: AgentCopywritingRequest,
                            user: str = Depends(get_current_user)):
    """第三阶段：读取旁白文案（幂等，供刷新/重进时恢复文案卡）。"""
    project = workflow._owned_project(pid, user)
    provider = model_client.load_config()
    return _sse(run_copywriting_agent(project, provider))


@router.post("/projects/{pid}/agent/copywriting/confirm")
async def agent_copywriting_confirm(pid: str, req: AgentCopywritingConfirmRequest,
                                    user: str = Depends(get_current_user)):
    """第三阶段确认：应用文案修改 → 生成分镜 → 输出分镜卡。"""
    project = workflow._owned_project(pid, user)
    workflow._state_guard(project, {"waiting_confirm", "failed"}, "确认文案")
    provider = model_client.load_config()
    return _sse(run_copywriting_confirm(project, provider, req.text))


@router.post("/projects/{pid}/agent/storyboard/confirm")
async def agent_storyboard_confirm(pid: str, req: AgentStoryboardConfirmRequest,
                                   user: str = Depends(get_current_user)):
    """第四阶段确认：应用分镜修改 → 输出音色与配乐选择卡。"""
    project = workflow._owned_project(pid, user)
    workflow._state_guard(project, {"waiting_storyboard_confirm", "plan_confirmed", "failed"},
                          "确认分镜")
    provider = model_client.load_config()
    return _sse(run_storyboard_confirm(project, provider, req.shots))


@router.post("/projects/{pid}/agent/media/confirm")
async def agent_media_confirm(pid: str, req: AgentMediaConfirmRequest,
                              user: str = Depends(get_current_user)):
    """第五阶段确认：应用音色/BGM → 生成全部 Segment（轮询）→ video_ready。

    允许从 failed 进来：服务重启会把 generating 的项目标成 failed（见
    repository.interrupt_unfinished），这时用户唯一的出路就是原样重试一次；
    挡掉 failed 会让对话卡死在「已中断」且没有任何可点的按钮。
    """
    project = workflow._owned_project(pid, user)
    workflow._state_guard(
        project,
        {"waiting_storyboard_confirm", "video_ready", "generating", "completed", "failed"},
        "确认音色配乐并生成",
    )
    provider = model_client.load_config()
    return _sse(run_media_confirm(project, provider, req.voice_id, req.bgm_id,
                                  req.explicit_none, req.candidate_task_id))


@router.get("/projects/{pid}/agent/media")
async def agent_media(pid: str, user: str = Depends(get_current_user)):
    """音色/配乐选择卡数据（幂等）：刷新页面或生成自定义音色后重新拉取。"""
    project = workflow._owned_project(pid, user)
    return {"project_id": pid, **media_payload(project)}


@router.get("/projects/{pid}/agent/voice-candidates")
async def agent_voice_candidates(pid: str, user: str = Depends(get_current_user)):
    """只轮询自定义音色候选：比整张选择卡轻，前端生成样本时按 2.5s 拉取。"""
    project = workflow._owned_project(pid, user)
    return {"project_id": pid,
            "voice_candidates": public_voice_candidates(project)}


@router.post("/projects/{pid}/agent/render")
async def agent_render(pid: str, req: AgentCopywritingRequest,
                       user: str = Depends(get_current_user)):
    """第六阶段：合成最终成片（轮询）→ 输出成片播放卡。"""
    project = workflow._owned_project(pid, user)
    # 同 media/confirm：服务重启会把 composing 标成 failed，必须允许原样重试
    workflow._state_guard(project, {"video_ready", "completed", "failed"}, "合成成片")
    provider = model_client.load_config()
    return _sse(run_render(project, provider))
