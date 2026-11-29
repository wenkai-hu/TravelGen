# -*- coding: utf-8 -*-
"""音色接口：预设列表、自定义音色候选生成、音色上传与确认。"""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, File, Form, UploadFile

from ...domain import project as P
from ...pipeline import media_catalog, voice_sample_pipeline
from ...schemas import VoiceCandidateRequest, VoiceSelectionRequest
from ...services import workflow
from ..deps import get_current_user

router = APIRouter(tags=["音色"])


@router.get("/voice-presets")
async def get_voice_presets(user: str = Depends(get_current_user)):
    return {"voices": [{key: value for key, value in item.items() if key != "local_path"}
                       for item in media_catalog.voice_presets()]}


@router.post("/projects/{pid}/voice-uploads", status_code=201)
async def upload_voice(pid: str,
                       file: UploadFile | None = File(None),
                       name: str | None = Form(None),
                       description: str | None = Form(None),
                       user: str = Depends(get_current_user)):
    """上传用户自己的参考音色：不经过 Seedance 生成，转码后直接进入音色库。

    音色来源不再局限于系统生成的候选；上传音频按预设口径转成 32kHz WAV，
    之后与预设音色走完全相同的确认/生成链路。
    """
    project = workflow._owned_project(pid, user)
    if file is None or not file.filename:
        workflow._err(400, "invalid_param", "请选择要上传的音频文件")
    data = await file.read(voice_sample_pipeline.UPLOAD_MAX_BYTES + 1)
    if not data:
        workflow._err(400, "invalid_param", "上传的音频文件是空的")
    if len(data) > voice_sample_pipeline.UPLOAD_MAX_BYTES:
        workflow._err(413, "file_too_large",
                      f"音频文件不能超过 {voice_sample_pipeline.UPLOAD_MAX_BYTES // (1024 * 1024)}MB")
    tid = workflow._new_id("voice")
    try:
        result = await asyncio.to_thread(
            voice_sample_pipeline.store_upload, pid, tid, data, file.filename,
            name, description)
    except ValueError as exc:
        workflow._err(400, "invalid_audio", str(exc))
    vid = f"custom_{tid}"
    result["voice_id"] = vid
    # 上传同样落一条 voice 任务：仓库据此把音频归档进 assets / voices。
    # 不挂到 project.voice_tasks —— 那是生成候选列表，上传不该多出一条待确认候选。
    task = P.VoiceTask(tid, pid, {"name": result["name"],
                                  "description": result["description"],
                                  "source": "upload",
                                  "original_filename": result["original_filename"]})
    task.status, task.progress, task.message = "completed", 100, "已上传你的参考音色"
    task.result = result
    P.VOICE_TASKS[tid] = task
    task.dump()
    saved = None
    if P.STORAGE is not None:
        saved = next((item for item in P.STORAGE.voices(user)
                      if item["voice_id"] == vid), None)
    if saved is None:  # 无数据库的文件存档模式：仍返回可直接确认的播放信息
        saved = {"voice_id": vid, "name": result["name"],
                 "description": result["description"],
                 "preview_url": result["preview_url"], "available": True}
    return {"project_id": pid, "voice": saved}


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
        failure_text = " ".join([
            str(previous.error or ""),
            str((previous.result or {}).get("error_detail") or ""),
        ])
        if (previous.status == "failed"
                and (previous.result or {}).get("seedance_task_id")
                and not previous.result.get("resume_attempted")
                # 内容/版权策略拒绝是模型侧无法重试的：恢复同一个任务只会再失败一次，
                # 直接新建任务，让用户按提示改描述。
                and not voice_sample_pipeline.is_policy_error(failure_text)):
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
    current = project.voice or {}
    same_reference = (
        current.get("status") == "selected"
        and bool(current.get("reference_sha256"))
        and current.get("reference_sha256") == voice.get("reference_sha256")
    )
    if same_reference:
        # 重复确认同一个音色：只刷新展示信息，不递增版本、不作废已生成素材。
        project.voice = {**current, **voice}
        P.recompute_project_status(project)
    else:
        version = int(current.get("version", 0)) + 1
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
