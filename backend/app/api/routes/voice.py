# -*- coding: utf-8 -*-
"""音色接口：预设列表、自定义音色候选生成、音色确认。"""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends

from ...domain import project as P
from ...pipeline import media_catalog
from ...schemas import VoiceCandidateRequest, VoiceSelectionRequest
from ...services import workflow
from ..deps import get_current_user

router = APIRouter(tags=["音色"])


@router.get("/voice-presets")
async def get_voice_presets(user: str = Depends(get_current_user)):
    return {"voices": [{key: value for key, value in item.items() if key != "local_path"}
                       for item in media_catalog.voice_presets()]}


@router.post("/projects/{pid}/voice-candidates", status_code=202)
async def create_voice_candidate(pid: str, req: VoiceCandidateRequest,
                                 user: str = Depends(get_current_user)):
    project = workflow._owned_project(pid, user)
    if any((task := P.load_voice_task(task_id)) is not None and task.status == "generating"
           for task_id in project.voice_tasks):
        workflow._err(409, "voice_generating", "已有自定义音色正在生成，请先等待完成")
    # 下载失败但已产生付费 Seedance 结果的任务，在视频源仍可能有效时恢复一次。
    for task_id in reversed(project.voice_tasks):
        previous = P.load_voice_task(task_id)
        if previous is None or previous.request.get("description") != req.description:
            continue
        if (previous.status == "failed"
                and (previous.result or {}).get("seedance_task_id")
                and not previous.result.get("resume_attempted")):
            try:
                fresh = datetime.now(timezone.utc) - datetime.fromisoformat(previous.created_at) < timedelta(hours=23)
            except (ValueError, TypeError):
                fresh = False
            if fresh:
                previous.result["resume_attempted"] = True
                previous.status, previous.progress = "generating", 15
                previous.message, previous.error = "正在恢复已生成的音色样本", None
                previous.dump()
                asyncio.create_task(workflow._run_voice_task(project, previous))
                return {"task_id": task_id, "project_id": pid,
                        "status": "generating", "progress": 15, "resumed": True}
        break
    tid = workflow._new_id("voice")
    task = P.VoiceTask(tid, pid, req.model_dump())
    P.VOICE_TASKS[tid] = task
    project.voice_tasks.append(tid)
    task.dump(), project.dump()
    asyncio.create_task(workflow._run_voice_task(project, task))
    return {"task_id": tid, "project_id": pid, "status": "generating", "progress": 0}


@router.put("/projects/{pid}/voice")
async def select_voice(pid: str, req: VoiceSelectionRequest,
                       user: str = Depends(get_current_user)):
    project = workflow._owned_project(pid, user)
    if P.active_segment_ids(project) or project.render.get("status") == "rendering":
        workflow._err(409, "project_busy", "视频正在生成或合成，请完成后再更换音色")
    if bool(req.voice_id) == bool(req.candidate_task_id):
        workflow._err(400, "invalid_param", "voice_id 与 candidate_task_id 必须且只能提供一个")
    if req.voice_id:
        selected = media_catalog.find_voice(req.voice_id)
        if selected:
            voice = {
                "source": "preset", "voice_id": selected["voice_id"], "name": selected["name"],
                "description": selected["description"], "reference_path": selected["local_path"],
                "preview_url": selected["preview_url"], "reference_sha256": selected["sha256"],
            }
        else:
            try:
                voice = P.STORAGE.voice_for_selection(user, req.voice_id) if P.STORAGE else None
            except FileNotFoundError as exc:
                workflow._err(409, "voice_file_missing", str(exc))
            if not voice:
                workflow._err(404, "voice_not_found", "音色不存在")
    else:
        task = P.load_voice_task(req.candidate_task_id)
        if task is None or task.project_id != pid:
            workflow._err(404, "voice_not_found", "自定义音色候选不存在")
        if task.status != "completed" or task.result.get("status") != "candidate_ready":
            workflow._err(409, "voice_not_ready", "自定义音色候选尚未生成完成")
        voice = dict(task.result)
        voice.pop("status", None)
    version = int((project.voice or {}).get("version", 0)) + 1
    project.voice = {"status": "selected", "version": version, **voice}
    for segment in project.storyboard.get("segments", []):
        if project.segment_tasks:
            segment["status"] = "stale"
    workflow._invalidate_render(project)
    if project.storyboard.get("segments"):
        project.status, project.progress, project.message = (
            "waiting_storyboard_confirm", 40, "参考音色已确认，可生成或重新生成镜头")
    project.dump()
    return {"project_id": pid, "voice": {
        key: value for key, value in project.voice.items()
        if key not in {"reference_path", "local_path", "raw_video_path"}
    }}
