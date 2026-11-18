# -*- coding: utf-8 -*-
"""视频生成接口：批量生成、任务查询、Shot/Segment 重新生成。"""
from __future__ import annotations

import asyncio

from fastapi import APIRouter, Depends

from ...domain import project as P
from ...pipeline import segment_planner
from ...schemas import GenerateSegmentsRequest, RegenerateSegmentRequest, RegenerateShotRequest
from ...services import workflow
from ..deps import get_current_user

router = APIRouter(tags=["生成"])


@router.post("/projects/{pid}/generate", status_code=202)
async def generate_batch(pid: str, req: GenerateSegmentsRequest, user: str = Depends(get_current_user)):
    project = workflow._owned_project(pid, user)
    workflow._require_storyboard(project)
    workflow._state_guard(project, {"waiting_storyboard_confirm", "generating", "video_ready"}, "生成视频")
    if not req.generate_video:
        workflow._err(400, "invalid_param", "generate_image 单独生成本版未实现（video-only）；请设 generate_video=true")
    # quick mode 下 voice 可以是 skipped，music 也可以跳过
    is_quick_mode = project.request.get("mode") == "quick"
    if not is_quick_mode and (project.voice or {}).get("status") != "selected":
        workflow._err(409, "voice_required", "请先选择并确认参考音色")
    if not is_quick_mode and (project.music or {}).get("status") not in {"selected", "explicit_none"}:
        workflow._err(409, "music_required", "请先选择 BGM，或明确选择无 BGM")
    segments = project.storyboard.get("segments", [])
    if not segments:
        workflow._err(409, "invalid_state", "Storyboard 尚未生成动态 Segment，请重新生成分镜")
    valid_segment_ids = {segment["segment_id"] for segment in segments}
    if req.shot_ids and req.segments:
        workflow._err(400, "invalid_param", "shot_ids 与 segments 只能传一个")
    if req.shot_ids:
        if project.storyboard.get("storyboard_version", 0) < 4:
            workflow._err(400, "invalid_param", "旧分镜请使用 segments 生成")
        selected = []
        for shot_id in dict.fromkeys(req.shot_ids):
            shot = workflow._find_shot(project, shot_id)
            selected.extend(shot.get("segment_ids", []))
    else:
        selected = list(dict.fromkeys(req.segments)) or [segment["segment_id"] for segment in segments]
    unknown = [segment_id for segment_id in selected if segment_id not in valid_segment_ids]
    if unknown:
        workflow._err(400, "invalid_param", f"segments 不存在: {unknown}，可用 {sorted(valid_segment_ids)}")
    workflow._guard_segments_available(project, selected)
    if project.storyboard.get("storyboard_version", 0) >= 4:
        completed = P.merge_segment_results(project)
        for segment_id in selected:
            previous = workflow._find_segment(project, segment_id).get("previous_segment_id")
            if previous and previous not in selected and completed.get(previous, {}).get("status") != "completed":
                workflow._err(409, "invalid_state", f"请先生成 {previous}，再续写 {segment_id}")
    ungrounded = [shot_id for segment_id in selected
                  for shot_id in workflow._find_segment(project, segment_id).get("shot_ids", [])
                  if not workflow._find_shot(project, shot_id).get("reference_asset_ids")]
    if project.visual_profile.get("reference_asset_ids") and ungrounded:
        workflow._err(409, "invalid_state", f"以下 Shot 尚未绑定实景参考图: {sorted(set(ungrounded))}")

    tid = workflow._new_id("st")
    snapshot = req.model_dump()
    snapshot.update({
        "segments": selected,
        "plan_version": project.plan_version,
        "storyboard_version": project.storyboard.get("storyboard_version", 3),
        "voice_version": project.voice.get("version"),
        "voice_reference_sha256": project.voice.get("reference_sha256"),
        "reference_version": project.reference_version,
    })
    task = P.SegmentTask(tid, pid, "batch", snapshot)
    task.init_segments([workflow._find_segment(project, segment_id) for segment_id in selected])
    P.SEGMENT_TASKS[tid] = task
    project.segment_tasks.append(tid)
    project.status, project.progress, project.message = "generating", 45, "Shot 视频生成中"
    task.dump(), project.dump()
    asyncio.create_task(workflow._run_segment_task(project, task, selected))
    return {"task_id": tid, "project_id": pid, "status": "generating", "progress": 0,
            "segments": task.segments}


@router.get("/tasks/{task_id}")
async def get_task_status(task_id: str, user: str = Depends(get_current_user)):
    task = workflow._get_task(task_id)
    workflow._owned_project(task.project_id, user)   # 任务归属项目，沿用项目归属校验
    data = task.to_dict()
    if data.get("kind") == "voice_candidate":
        data["result"] = {
            key: value for key, value in data.get("result", {}).items()
            if key not in {"reference_path", "local_path", "raw_video_path"}
        }
    if "segments" in data:
        private_fields = {"raw_path", "normalized_av_path", "native_audio_path", "source_video_url"}
        data["segments"] = [
            {key: value for key, value in segment.items() if key not in private_fields}
            for segment in data["segments"]
        ]
    if data.get("kind") in {"render", "mix"}:
        data["result"] = dict(data.get("result") or {})
        for variant in ("clean", "with_bgm", "bgm_bed"):
            if data.get("result", {}).get(variant):
                data["result"][variant] = {
                    key: value for key, value in data["result"][variant].items()
                    if key != "local_path"
                }
    return data


@router.post("/projects/{pid}/shots/{shot_id}/regenerate", status_code=202)
async def regenerate_shot(pid: str, shot_id: int, req: RegenerateShotRequest, user: str = Depends(get_current_user)):
    project = workflow._owned_project(pid, user)
    workflow._require_storyboard(project)
    workflow._state_guard(project, {"waiting_storyboard_confirm", "generating", "video_ready", "completed"}, "重新生成")
    # quick mode 下 voice 可以是 skipped
    is_quick_mode = project.request.get("mode") == "quick"
    if not is_quick_mode and (project.voice or {}).get("status") != "selected":
        workflow._err(409, "voice_required", "请先选择并确认参考音色")
    shot = workflow._find_shot(project, shot_id)
    segment = segment_planner.segment_for_shot(project.storyboard, shot_id)
    if segment is None:
        workflow._err(409, "invalid_state", "该 Shot 不属于动态 Segment，请重新生成分镜")
    target_ids = shot.get("segment_ids") or [segment["segment_id"]]
    workflow._guard_segments_available(project, target_ids)
    if req.prompt and req.prompt.strip() and req.prompt.strip() != shot.get("prompt"):
        shot["prompt"] = req.prompt.strip()   # prompt 变化先写回分镜，新任务自然覆盖旧结果
        for target_id in target_ids:
            workflow._find_segment(project, target_id)["status"] = "stale"
        project.dump()
    segment_id = target_ids[0]
    for target_id in target_ids:
        workflow._find_segment(project, target_id)["status"] = "stale"
    workflow._invalidate_render(project)
    tid = workflow._new_id("st")
    snapshot = {"segments": target_ids, "regenerate": req.model_dump(),
                "voice_version": project.voice.get("version"),
                "voice_reference_sha256": project.voice.get("reference_sha256"),
                "reference_version": project.reference_version}
    task = P.SegmentTask(tid, pid, "single", snapshot)
    task.init_segments([workflow._find_segment(project, target_id) for target_id in target_ids])
    P.SEGMENT_TASKS[tid] = task
    project.segment_tasks.append(tid)
    project.status, project.progress = "generating", 45
    project.message = f"重新生成 Shot {shot_id}"
    task.dump(), project.dump()
    asyncio.create_task(workflow._run_segment_task(project, task, target_ids))
    return {"task_id": tid, "shot_id": shot_id, "segment_id": segment_id,
            "segment_ids": target_ids, "status": "generating", "regeneration_unit": "shot"}


@router.post("/projects/{pid}/segments/{segment_id}/regenerate", status_code=202)
async def regenerate_segment(pid: str, segment_id: str, req: RegenerateSegmentRequest,
                             user: str = Depends(get_current_user)):
    project = workflow._owned_project(pid, user)
    workflow._require_storyboard(project)
    workflow._state_guard(project, {"waiting_storyboard_confirm", "generating", "video_ready", "completed"}, "重新生成")
    if (project.voice or {}).get("status") != "selected":
        workflow._err(409, "voice_required", "请先选择并确认参考音色")
    segment = workflow._find_segment(project, segment_id)
    if project.storyboard.get("storyboard_version", 0) >= 4:
        return await regenerate_shot(pid, segment["shot_ids"][0],
                                     RegenerateShotRequest(reason=req.reason), user)
    workflow._guard_segments_available(project, [segment_id])
    if req.transition_note is not None:
        note = req.transition_note.strip()
        if len(note) > 500:
            workflow._err(400, "invalid_param", "transition_note 最多 500 字")
        segment["transition_note"] = note
    segment["status"] = "stale"
    workflow._invalidate_render(project)
    tid = workflow._new_id("st")
    snapshot = {"segments": [segment_id], "regenerate": req.model_dump(),
                "voice_version": project.voice.get("version"),
                "voice_reference_sha256": project.voice.get("reference_sha256"),
                "reference_version": project.reference_version}
    task = P.SegmentTask(tid, pid, "single", snapshot)
    task.init_segments([segment])
    P.SEGMENT_TASKS[tid] = task
    project.segment_tasks.append(tid)
    project.status, project.progress, project.message = "generating", 45, f"重新生成 {segment_id}"
    task.dump(), project.dump()
    asyncio.create_task(workflow._run_segment_task(project, task, [segment_id]))
    return {"task_id": tid, "project_id": pid, "segment_id": segment_id, "status": "generating"}
