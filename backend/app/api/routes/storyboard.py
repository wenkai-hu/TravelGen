# -*- coding: utf-8 -*-
"""创作方案与分镜接口：快速分镜、方案确认、分镜生成、Shot/Segment 编辑。"""
from __future__ import annotations

import asyncio
import copy

from fastapi import APIRouter, Depends

from ...domain import project as P
from ...pipeline import segment_planner, visual_rag
from ...pipeline import validate as v
from ...pipeline.demo import parse_script
from ...pipeline.pipeline import _parse_cw
from ...schemas import ConfirmPlanRequest, SegmentPatch, ShotPatch, StoryboardRequest
from ...services import workflow
from ..deps import get_current_user

router = APIRouter(tags=["分镜"])


@router.post("/projects/{pid}/quick-storyboard", status_code=202)
async def create_quick_storyboard(pid: str, user: str = Depends(get_current_user)):
    """模式B：选完参考图直接生成分镜（仅画面，没有旁白文案）"""
    project = workflow._owned_project(pid, user)
    if project.request.get("mode") != "quick":
        workflow._err(409, "invalid_mode", "请使用「完整故事」模式或改用 storyboard 接口")
    workflow._state_guard(project, {"analyzing_references", "waiting_reference_confirm", "waiting_quick_storyboard"}, "快速生成分镜")
    project.status, project.progress, project.message = "quick_storyboarding", 18, "正在快速生成分镜…"
    project.dump()
    asyncio.create_task(workflow._run_quick_storyboard(project))
    return {"project_id": pid, "status": "quick_storyboarding", "progress": 18, "message": "正在快速生成分镜…"}


@router.put("/projects/{pid}/plan")
async def confirm_plan(pid: str, req: ConfirmPlanRequest, user: str = Depends(get_current_user)):
    project = workflow._owned_project(pid, user)
    if project.status != "waiting_confirm":
        workflow._state_guard(project, {"waiting_confirm"}, "确认方案")
    cw = _parse_cw(req.copywriting)
    if not cw["paragraphs"]:
        # 兜底：用户编辑可能丢了【0-15s】时间戳标记，整段当一个段落（前端体验优先，不拒绝）
        cw = {"titles": cw["titles"], "hashtags": cw["hashtags"],
              "paragraphs": [{"idx": 1, "text": req.copywriting.strip(),
                              "duration_s": project.request.get("duration_s", 60)}]}
    # 发布素材保真：用户文本不含《》/# 时 _parse_cw 抓不到标题/标签，沿用确认前生成的
    if cw["titles"] == ["无标题"] and project.copywriting.get("titles"):
        cw["titles"] = project.copywriting["titles"]
    if not cw["hashtags"] and project.copywriting.get("hashtags"):
        cw["hashtags"] = project.copywriting["hashtags"]
    project.copywriting = cw
    project.draft.pop("plan", None)
    project.script = parse_script(cw)
    project.plan_version += 1
    project.plan_id = f"plan_{project.project_id}_v{project.plan_version}"
    project.storyboard = {}            # 文案变了，旧分镜失效
    project.segment_tasks = []
    project.music = {"status": "none", "version": (project.music or {}).get("version", 0),
                     "recommendation_status": "none", "recommendation": None}
    project.render_tasks = []
    project.render = {"status": "none", "version": (project.render or {}).get("version", 0)}
    project.final_video = {"status": "none", "url": "", "preview_url": "",
                           "duration_s": 0,
                           "resolution": project.request.get("resolution", "1080p"),
                           "aspect_ratio": project.request.get("aspect_ratio", "9:16")}
    project.status, project.progress, project.message = "plan_confirmed", 15, "方案已确认"
    project.dump()
    return {"project_id": pid, "status": "plan_confirmed",
            "plan_id": project.plan_id, "progress": 15}


@router.post("/projects/{pid}/storyboard", status_code=202)
async def create_storyboard(pid: str, req: StoryboardRequest, user: str = Depends(get_current_user)):
    project = workflow._owned_project(pid, user)
    recoverable_storyboard_failure = project.status == "failed" and bool(project.copywriting)
    if req.replan:
        workflow._state_guard(project, {"waiting_storyboard_confirm", "video_ready", "completed"}, "重新规划分镜")
    elif project.status != "plan_confirmed" and not recoverable_storyboard_failure:
        workflow._state_guard(project, {"plan_confirmed"}, "生成分镜")
    if req.plan_id and req.plan_id != project.plan_id:
        workflow._err(409, "invalid_state", f"plan_id 不匹配（当前 {project.plan_id}）")
    project.status, project.progress, project.message = "storyboarding", 20, "正在拆分分镜…"
    project.dump()
    asyncio.create_task(workflow._run_storyboard(project, replan=req.replan))
    return {"project_id": pid, "status": "storyboarding", "progress": 20, "message": "正在拆分分镜…"}


@router.put("/projects/{pid}/shots/{shot_id}")
async def update_shot(pid: str, shot_id: int, patch: ShotPatch, user: str = Depends(get_current_user)):
    project = workflow._owned_project(pid, user)
    workflow._require_storyboard(project)
    workflow._state_guard(project, {"waiting_storyboard_confirm", "generating", "video_ready", "completed"}, "修改分镜")
    shot = workflow._find_shot(project, shot_id)
    segment = segment_planner.segment_for_shot(project.storyboard, shot_id)
    if segment is None:
        workflow._err(409, "invalid_state", "该 Shot 不属于动态 Segment，请重新生成分镜")
    shot_segment_ids = shot.get("segment_ids") or [segment["segment_id"]]
    if patch.duration_s is not None and P.active_segment_ids(project):
        workflow._err(409, "segment_generating", "修改 Shot 时长前请等待当前 Segment 生成完成")
    if patch.duration_s is None:
        workflow._guard_segments_available(project, shot_segment_ids)
    upd = patch.model_dump(exclude_none=True)
    if "reference_asset_ids" in upd:
        ids = list(dict.fromkeys(upd["reference_asset_ids"]))
        if project.storyboard.get("storyboard_version", 0) >= 4 and len(ids) != 1:
            workflow._err(400, "invalid_param", "每个 Shot 必须且只能绑定一张参考图")
        if len(ids) > visual_rag.MAX_REFERENCES_PER_SHOT:
            workflow._err(400, "invalid_param",
                          f"单个 Shot 最多绑定 {visual_rag.MAX_REFERENCES_PER_SHOT} 张参考图")
        valid_ids = {asset.get("asset_id") for asset in project.reference_assets
                     if asset.get("analysis_status") == "completed"}
        unknown = [asset_id for asset_id in ids if asset_id not in valid_ids]
        if unknown:
            workflow._err(400, "invalid_param", f"参考图不存在或分析未完成: {unknown}")
        if project.storyboard.get("storyboard_version", 0) >= 4:
            used_elsewhere = {aid for item in segment_planner.flatten_shots(project.storyboard)
                              if item.get("shot_id") != shot_id
                              for aid in item.get("reference_asset_ids", [])}
            if ids[0] in used_elsewhere:
                workflow._err(400, "invalid_param", "这张参考图已被其他 Shot 使用；每张图全片只能使用一次")
        upd["reference_asset_ids"] = ids
    ok, errs, norm = v.validate_shot_patch(upd)
    if not ok:
        workflow._err(400, "invalid_param", "；".join(errs[:4]))
    # 先校验修改后的 Segment 图片总数，避免 update 后才发现超限留下半成品。
    if project.storyboard.get("storyboard_version", 0) < 4 and segment and "reference_asset_ids" in norm:
        segment_refs = []
        for member_id in segment.get("shot_ids", []):
            refs = norm["reference_asset_ids"] if member_id == shot_id else workflow._find_shot(project, member_id).get("reference_asset_ids", [])
            for asset_id in refs:
                if asset_id not in segment_refs:
                    segment_refs.append(asset_id)
        if len(segment_refs) > visual_rag.MAX_REFERENCES_PER_SEGMENT:
            workflow._err(400, "invalid_param",
                          f"修改后 {segment['segment_id']} 共 {len(segment_refs)} 张参考图，超过 Segment 上限 {visual_rag.MAX_REFERENCES_PER_SEGMENT}")
    invalidated_ids = []
    if "duration_s" in norm:
        candidate = copy.deepcopy(project.storyboard)
        candidate_shot = next(item for item in segment_planner.flatten_shots(candidate)
                              if item.get("shot_id") == shot_id)
        candidate_shot.update(norm)
        if "reference_asset_ids" in norm:
            candidate_shot["reference_roles"] = [
                {"asset_id": aid, "role": "identity_and_composition" if i == 0 else "detail"}
                for i, aid in enumerate(norm["reference_asset_ids"])
            ]
            candidate_shot["grounding_strength"] = "strong" if norm["reference_asset_ids"] else "none"
        total_duration = sum(int(item.get("duration_s", 0))
                             for item in segment_planner.flatten_shots(candidate))
        if not 15 <= total_duration <= 120:
            workflow._err(400, "invalid_param", "修改后全片总时长需保持在 15–120 秒")
        try:
            project.storyboard = segment_planner.attach_segment_plan(candidate)
        except ValueError as exc:
            workflow._err(400, "invalid_param", str(exc))
        project.request["duration_s"] = total_duration
        shot = workflow._find_shot(project, shot_id)
        for item in project.storyboard.get("segments", []):
            item["status"] = "stale" if project.segment_tasks else "pending"
            invalidated_ids.append(item["segment_id"])
        workflow._invalidate_render(project)
        project.status, project.progress = "waiting_storyboard_confirm", 40
        project.message = "Shot 时长已修改，全部镜头已重新动态分组"
        segment = segment_planner.segment_for_shot(project.storyboard, shot_id)
    else:
        shot.update(norm)
        if "reference_asset_ids" in norm:
            shot["reference_roles"] = [
                {"asset_id": aid, "role": "identity_and_composition" if i == 0 else "detail"}
                for i, aid in enumerate(norm["reference_asset_ids"])
            ]
            shot["grounding_strength"] = "strong" if norm["reference_asset_ids"] else "none"
        for affected_id in shot_segment_ids:
            affected = segment_planner.refresh_segment(project.storyboard, affected_id)
            affected["status"] = "stale"
            invalidated_ids.append(affected_id)
        segment = segment_planner.find_segment(project.storyboard, shot_segment_ids[0])
        workflow._invalidate_render(project)
        project.status, project.progress = "waiting_storyboard_confirm", 40
        project.message = f"Shot {shot_id} 已修改，需要重新生成"
    project.dump()
    return {"project_id": pid, "shot_id": shot_id, "status": "updated", "shot": shot,
            "invalidated_segment_id": segment.get("segment_id") if segment else None,
            "invalidated_segment_ids": invalidated_ids}


@router.put("/projects/{pid}/segments/{segment_id}")
async def update_segment(pid: str, segment_id: str, patch: SegmentPatch,
                         user: str = Depends(get_current_user)):
    project = workflow._owned_project(pid, user)
    workflow._require_storyboard(project)
    workflow._state_guard(project, {"waiting_storyboard_confirm", "generating", "video_ready", "completed"}, "修改 Segment")
    segment = workflow._find_segment(project, segment_id)
    if project.storyboard.get("storyboard_version", 0) >= 4:
        workflow._err(400, "invalid_param", "新分镜按 Shot 生成，请直接编辑 Shot 的画面 Prompt")
    workflow._guard_segments_available(project, [segment_id])
    update = patch.model_dump(exclude_none=True)
    if "transition_note" in update:
        note = update["transition_note"].strip()
        if len(note) > 500:
            workflow._err(400, "invalid_param", "transition_note 最多 500 字")
        segment["transition_note"] = note
    segment["status"] = "stale"
    workflow._invalidate_render(project)
    project.status, project.progress = "waiting_storyboard_confirm", 40
    project.message = f"{segment_id} 已修改，需要重新生成"
    project.dump()
    return {"project_id": pid, "segment_id": segment_id, "status": "updated", "segment": segment}
