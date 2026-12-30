# -*- coding: utf-8 -*-
"""创作方案与分镜接口：快速分镜、方案确认、分镜生成、Shot/Segment 编辑。"""
from __future__ import annotations

import asyncio
import copy
import os

from fastapi import APIRouter, Depends, File, UploadFile
from pydantic import BaseModel

from ...domain import project as P
from ...pipeline import model_client, segment_planner, visual_rag, vlm_client
from ...pipeline import validate as v
from ...pipeline.demo import parse_script
from ...pipeline.pipeline import _parse_cw
from ...pipeline.validate import clean_hashtags, clean_titles
from ...schemas import ConfirmPlanRequest, SegmentPatch, ShotPatch, StoryboardRequest
from ...services import workflow
from ..deps import get_current_user

router = APIRouter(tags=["分镜"])


@router.post("/projects/{pid}/quick-storyboard", status_code=202)
async def create_quick_storyboard(pid: str, user: str = Depends(get_current_user)):
    """模式B：选完参考图直接生成分镜（仅画面，没有旁白文案）"""
    project = workflow._owned_project(pid, user)
    if project.request.get("mode") != "quick":
        workflow._err(409, "invalid_mode", "当前项目不是「仅视频」模式，请改用 storyboard 接口")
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
    cw = _parse_cw(req.copywriting, project.request.get("duration_s"))
    if not cw["paragraphs"]:
        # 兜底：用户编辑可能丢了【0-15s】时间戳标记，整段当一个段落（前端体验优先，不拒绝）
        cw = {"titles": cw["titles"], "hashtags": cw["hashtags"],
              "paragraphs": [{"idx": 1, "text": req.copywriting.strip(),
                              "duration_s": project.request.get("duration_s", 60)}]}
    # 发布素材保真：用户文本不含《》/# 时 _parse_cw 抓不到标题/标签，沿用确认前生成的。
    # 沿用前必须清洗：历史脏数据里这两个字段带 JSON 尾巴（如 ``#西湖秋色",``）。
    if cw["titles"] == ["无标题"] and project.copywriting.get("titles"):
        cw["titles"] = clean_titles(project.copywriting["titles"]) or cw["titles"]
    if not cw["hashtags"] and project.copywriting.get("hashtags"):
        cw["hashtags"] = clean_hashtags(project.copywriting["hashtags"])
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


class ReopenPlanRequest(BaseModel):
    """回退请求体。

    allow_failed 只给工作台「流程执行失败」页用：分镜生成失败后要回方案页改文案。
    agent 侧（对话里返回修改文案）不传该字段，保持原有状态守卫不变。
    """
    allow_failed: bool = False


@router.post("/projects/{pid}/plan/reopen")
async def reopen_plan(pid: str, req: ReopenPlanRequest | None = None,
                      user: str = Depends(get_current_user)):
    """从分镜/音色阶段返回方案确认：只回退状态，不改内容；重新确认时才作废下游。

    返回后用户可以在方案页改文案；若再次确认方案，confirm_plan 会清空旧分镜、
    镜头任务与成片（需要重新生成），这一步不会在本接口里提前发生。
    """
    project = workflow._owned_project(pid, user)
    if P.active_segment_ids(project) or project.render.get("status") == "rendering":
        workflow._err(409, "project_busy", "视频正在生成或合成，请完成后再返回修改方案")
    allowed = {"waiting_storyboard_confirm", "video_ready", "completed"}
    if req is not None and req.allow_failed:
        allowed.add("failed")
    workflow._state_guard(project, allowed, "返回修改方案")
    if project.status == "failed" and not project.copywriting.get("paragraphs"):
        workflow._err(409, "invalid_state", "文案还没生成完成，请先重试当前步骤再返回修改")
    project.status, project.progress, project.message = (
        "waiting_confirm", 15, "已返回方案确认，可修改文案后重新确认")
    project.dump()
    return {"project_id": pid, "status": project.status, "progress": project.progress,
            "message": project.message}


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
        # 同一张参考图允许被多个 Shot 复用（不同镜头可以展现同一张照片的不同特点）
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


class LibraryShotReferenceRequest(BaseModel):
    """从平台图片素材库挑一张图作为某个 Shot 的参考图。"""
    image_id: str


@router.post("/projects/{pid}/shots/{shot_id}/reference-upload")
async def replace_shot_reference(pid: str, shot_id: int,
                                 file: UploadFile | None = File(None),
                                 user: str = Depends(get_current_user)):
    """给单个 Shot 换一张参考图（从本机上传图片）。

    平台的内容安全会拦截含真人的参考图（PrivacyInformation）。这个入口让用户不必
    推翻整个项目重来：换图后只作废该 Shot 所在 Segment，重新生成即可。
    """
    project = workflow._owned_project(pid, user)
    # failed 也放行：服务中断/生成失败后用户仍要能换参考图再重试（同合成/生成接口）。
    workflow._state_guard(project, {"waiting_storyboard_confirm", "generating",
                                    "video_ready", "completed", "failed"}, "更换参考图")
    shot, shot_segment_ids = _shot_reference_context(project, shot_id)
    if file is None or not file.filename:
        workflow._err(400, "invalid_param", "请选择要上传的参考图")
    data = await file.read(visual_rag.MAX_IMAGE_BYTES + 1)
    return await _apply_shot_reference(project, shot_id, shot, shot_segment_ids,
                                       data, file.filename)


@router.post("/projects/{pid}/shots/{shot_id}/reference-from-library")
async def replace_shot_reference_from_library(pid: str, shot_id: int,
                                              req: "LibraryShotReferenceRequest",
                                              user: str = Depends(get_current_user)):
    """给单个 Shot 换一张参考图（从平台图片素材库里选）。

    与「本机上传」共用同一套落盘 / VLM 分析 / 绑定逻辑：素材库里选中的图会被复制成本
    项目不可变的参考图资产（原图之后被删/改名都不影响已生成的镜头）。
    换图后只作废该 Shot 所在 Segment，重新生成即可。
    """
    project = workflow._owned_project(pid, user)
    # failed 也放行：服务中断/生成失败后用户仍要能换参考图再重试（同合成/生成接口）。
    workflow._state_guard(project, {"waiting_storyboard_confirm", "generating",
                                    "video_ready", "completed", "failed"}, "更换参考图")
    shot, shot_segment_ids = _shot_reference_context(project, shot_id)
    if P.STORAGE is None:
        workflow._err(503, "library_unavailable", "素材库尚未就绪，请稍后再试")
    found = P.STORAGE.image_for_download(user, str(req.image_id or "").strip())
    if not found:
        workflow._err(404, "image_not_found", "素材库图片不存在或无权访问")
    path, label = found
    if not path.is_file():
        workflow._err(404, "image_not_found", "素材库图片文件已丢失，请重新选择")
    try:
        data = await asyncio.to_thread(path.read_bytes)
    except OSError as exc:
        workflow._err(500, "image_read_failed", f"读取素材库图片失败：{exc}")
    return await _apply_shot_reference(project, shot_id, shot, shot_segment_ids,
                                       data, f"{label}{path.suffix}")


def _shot_reference_context(project, shot_id: int):
    """换参考图前的公共校验：Shot 存在、属于动态 Segment、该 Segment 没在生成中。"""
    workflow._require_storyboard(project)
    shot = workflow._find_shot(project, shot_id)
    segment = segment_planner.segment_for_shot(project.storyboard, shot_id)
    if segment is None:
        workflow._err(409, "invalid_state", "该 Shot 不属于动态 Segment，请重新生成分镜")
    shot_segment_ids = shot.get("segment_ids") or [segment["segment_id"]]
    workflow._guard_segments_available(project, shot_segment_ids)
    return shot, shot_segment_ids


async def _apply_shot_reference(project, shot_id: int, shot: dict,
                                shot_segment_ids: list[str], data: bytes,
                                filename: str) -> dict:
    """把一张图片落盘、做 VLM 分析并绑定为 Shot 参考图（本机上传 / 素材库选图共用）。

    返回接口响应；副作用：只作废该 Shot 所在 Segment，并让旧成片退出权威状态。
    """
    if not data:
        workflow._err(400, "invalid_param", "参考图是空的")
    if len(data) > visual_rag.MAX_IMAGE_BYTES:
        workflow._err(413, "file_too_large",
                      f"图片不能超过 {visual_rag.MAX_IMAGE_BYTES // (1024 * 1024)}MB")
    request = project.request or {}
    try:
        asset = await asyncio.to_thread(
            visual_rag.store_upload, project.project_id, data,
            request.get("city", ""), request.get("location", ""),
            os.path.basename(str(filename or "")))
    except Exception as exc:
        workflow._err(400, "invalid_image", f"{type(exc).__name__}: {exc}")

    asset_id = asset["asset_id"]
    # 同一张参考图允许被多个 Shot 复用：不同镜头可以各自展现同一张照片的不同特点
    existing = next((item for item in project.reference_assets
                     if item.get("asset_id") == asset_id), None)
    asset = existing or asset
    if asset.get("analysis_status") != "completed":
        provider = model_client.load_vlm_config()
        if provider is None:
            workflow._err(503, "vlm_unavailable", "视觉模型未配置，暂时无法分析新参考图")
        try:
            observation = await asyncio.to_thread(
                vlm_client.analyze_image, provider, asset["local_path"])
        except Exception as exc:
            workflow._err(502, "vlm_failed", f"参考图分析失败：{type(exc).__name__}: {exc}")
        if not observation or not observation.get("analysis"):
            workflow._err(502, "vlm_failed", "参考图分析没有返回有效结果，请换一张图重试")
        asset["observation"] = observation
        asset["analysis_status"] = "completed"
    if existing is None:
        project.reference_assets.append(asset)

    project.reference_version += 1
    project.visual_profile = visual_rag.build_visual_profile(
        request.get("city", ""), request.get("location", ""), project.reference_assets)
    entry = next((item for item in project.visual_profile.get("view_catalog", [])
                  if item.get("asset_id") == asset_id), {})
    visual_rag._apply_visual_anchors(shot, entry)
    shot["reference_asset_ids"] = [asset_id]
    for sid in shot_segment_ids:
        affected = segment_planner.refresh_segment(project.storyboard, sid)
        affected["status"] = "stale"
    project.visual_assets = visual_rag.public_visual_assets(project)
    workflow._invalidate_render(project)
    project.status, project.progress = "waiting_storyboard_confirm", 40
    project.message = f"Shot {shot_id} 的参考图已更换，请重新生成该镜头"
    project.dump()
    return {
        "project_id": project.project_id, "shot_id": shot_id, "status": "updated",
        "asset": {"asset_id": asset_id, "url": asset.get("cached_url"),
                  "name": asset.get("title") or "实景参考"},
        "invalidated_segment_ids": list(shot_segment_ids),
    }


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
