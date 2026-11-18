# -*- coding: utf-8 -*-
"""最终合成接口：合成、混音、成片状态查询。"""
from __future__ import annotations

import asyncio

from fastapi import APIRouter, Depends

from ...domain import project as P
from ...schemas import RenderMixRequest, RenderRequest
from ...services import workflow
from ..deps import get_current_user

router = APIRouter(tags=["合成"])


@router.post("/projects/{pid}/render", status_code=202)
async def create_render(pid: str, req: RenderRequest | None = None,
                        user: str = Depends(get_current_user)):
    project = workflow._owned_project(pid, user)
    workflow._state_guard(project, {"video_ready", "completed"}, "合成最终视频")
    if any((task := P.load_render_task(task_id)) is not None and task.status == "rendering"
           for task_id in project.render_tasks):
        workflow._err(409, "rendering", "最终视频正在合成，请勿重复提交")
    all_ids = [segment["segment_id"] for segment in project.storyboard.get("segments", [])]
    requested = list(dict.fromkeys((req or RenderRequest()).segment_ids))
    if requested and requested != all_ids:
        workflow._err(400, "invalid_param", "最终成片必须按时间轴包含全部 Segment")
    results = P.merge_segment_results(project)
    missing = [segment_id for segment_id in all_ids
               if results.get(segment_id, {}).get("status") != "completed"]
    if missing:
        workflow._err(409, "invalid_state", f"以下 Segment 尚未生成或已失效: {missing}")
    # quick mode 下 voice 可以是 skipped，music 也可以跳过
    is_quick_mode = project.request.get("mode") == "quick"
    if not is_quick_mode and (project.voice or {}).get("status") != "selected":
        workflow._err(409, "voice_required", "参考音色未确认")
    if not is_quick_mode and (project.music or {}).get("status") not in {"selected", "explicit_none"}:
        workflow._err(409, "music_required", "请先选择 BGM，或明确选择无 BGM")
    request = (req or RenderRequest()).model_dump()
    request["segment_ids"] = all_ids
    request["voice_version"] = project.voice.get("version")
    request["voice_reference_sha256"] = project.voice.get("reference_sha256")
    request["music_version"] = project.music.get("version")
    tid = workflow._new_id("rt")
    task = P.RenderTask(tid, pid, request)
    P.RENDER_TASKS[tid] = task
    project.render_tasks.append(tid)
    project.render = {"status": "rendering", "version": (project.render or {}).get("version", 0),
                      "task_id": tid}
    project.status, project.progress, project.message = "composing", 90, "正在拼接 Seedance 原生音视频并混合所选 BGM"
    task.dump(), project.dump()
    asyncio.create_task(workflow._run_render_task(project, task))
    return {"task_id": tid, "project_id": pid, "status": "rendering", "progress": 0}


@router.post("/projects/{pid}/render/mix", status_code=202)
async def mix_render(pid: str, req: RenderMixRequest,
                     user: str = Depends(get_current_user)):
    project = workflow._owned_project(pid, user)
    workflow._state_guard(project, {"completed"}, "调整成片音量")
    if not project.final_video.get("bgm_bed") or not project.final_video.get("clean"):
        workflow._err(409, "mix_tracks_unavailable", "当前成片没有独立 BGM 声轨，请重新合成最终视频")
    if any((task := P.load_render_task(task_id)) is not None and task.status == "rendering"
           for task_id in project.render_tasks):
        workflow._err(409, "rendering", "已有混音任务正在进行")
    tid = workflow._new_id("rt")
    task = P.RenderTask(tid, pid, {
        **req.model_dump(), "mix_version": int(project.final_video.get("mix_version", 0)) + 1,
        "render_version": project.final_video.get("version"),
        "music_version": project.music.get("version"),
    })
    task.kind = "mix"
    P.RENDER_TASKS[tid] = task
    project.render_tasks.append(tid)
    task.dump(), project.dump()
    asyncio.create_task(workflow._run_mix_task(project, task))
    return {"task_id": tid, "project_id": pid, "status": "rendering"}


@router.get("/projects/{pid}/render/status")
async def render_status(pid: str, user: str = Depends(get_current_user)):
    project = workflow._owned_project(pid, user)
    task = P.load_render_task(project.render_tasks[-1]) if project.render_tasks else None
    return {"task_id": task.task_id if task else None,
            "status": task.status if task else project.render.get("status", "none"),
            "progress": task.progress if task else 0,
            "message": task.message if task else "",
            "video": project.to_dict().get("final_video", {})}
