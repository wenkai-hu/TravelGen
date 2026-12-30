# -*- coding: utf-8 -*-
"""项目生命周期接口：创建、列表、查询、草稿、启动、重命名、删除、重试。"""
from __future__ import annotations

import asyncio

from fastapi import APIRouter, Depends

from ...domain import project as P
from ...schemas import GenerateRequest, NewDraft, DraftPatch, NamePatch
from ...services import workflow
from ..deps import get_current_user

router = APIRouter(tags=["项目"])


@router.post("/projects", status_code=202)
async def create_project(req: GenerateRequest, user: str = Depends(get_current_user)):
    return await workflow._start_project(req, user)


@router.post("/project-drafts", status_code=201)
async def create_draft(req: NewDraft, user: str = Depends(get_current_user)):
    project = P.Project(workflow._new_id("p"), req.request, username=user)
    project.status = "draft"
    P.PROJECTS[project.project_id] = project
    project.dump()
    return {"project_id": project.project_id}


@router.patch("/projects/{pid}/draft")
async def save_draft(pid: str, req: DraftPatch, user: str = Depends(get_current_user)):
    project = workflow._owned_project(pid, user)
    if req.section == "input":
        if project.status != "draft":
            workflow._err(409, "not_draft", "该项目已开始创作，请从项目页继续")
        previous_theme = project.request.get("theme") or "未命名项目"
        project.request = req.data or {}
        if project.name == previous_theme:
            project.name = project.request.get("theme") or "未命名项目"
    if req.data is None:
        project.draft.pop(req.section, None)
    else:
        project.draft[req.section] = req.data
    project.dump()
    return {"saved_at": project.updated_at}


@router.post("/projects/{pid}/start", status_code=202)
async def start_draft(pid: str, req: GenerateRequest, user: str = Depends(get_current_user)):
    project = workflow._owned_project(pid, user)
    if project.status != "draft":
        workflow._err(409, "not_draft", "项目已经开始，请继续原项目")
    return await workflow._start_project(req, user, project)


@router.get("/projects")
async def list_projects(user: str = Depends(get_current_user)):
    items = []
    for p in P.list_projects(user):
        if p.username != user:
            continue
        segment_clips = P.merge_segment_results(p)
        cover = next((asset.get("image_url") or asset.get("url") for asset in p.reference_assets
                      if asset.get("image_url") or asset.get("url")), None)
        if not cover:
            assets = ((p.visual_assets or {}).get("ref_images") or
                      (p.visual_assets or {}).get("kb_images") or [])
            cover = assets[0].get("url") if assets else None
        items.append({
            "project_id": p.project_id,
            "name": p.name,
            "resume_url": workflow.project_resume_url(p),
            "message": p.message,
            "completed_shots": sum(
                1 for scene in p.storyboard.get("scenes", []) for shot in scene.get("shot_list", [])
                if (ids := shot.get("segment_ids") or [s["segment_id"] for s in p.storyboard.get("segments", [])
                                                       if shot["shot_id"] in s.get("shot_ids", [])])
                and all(segment_clips.get(sid, {}).get("status") == "completed" for sid in ids)),
            "theme": p.request.get("theme", ""),
            "scene_type": p.request.get("scene_type", ""),
            "status": p.status,
            "progress": p.progress,
            "duration_s": p.request.get("duration_s", 0),
            "shot_count": sum(len(scene.get("shot_list", [])) for scene in p.storyboard.get("scenes", [])),
            "segment_count": len(p.storyboard.get("segments", [])),
            "cover_url": cover,
            "created_at": p.created_at,
            "updated_at": p.updated_at,
        })
    return {"projects": items}


# 读接口只在「方案已确认之后」的下游状态上用镜头结果重算状态。
# 用户在工作台主动回退到方案待确认（waiting_confirm）后，库里的旧镜头任务仍是上一次
# 的结果：若无条件重算，GET 一读就把状态推回 video_ready，方案页立刻被重定向回分镜页，
# 「返回上一阶段」看起来只转了一下。回退本身只改状态，下游内容留到重新确认方案时才作废。
_RECOMPUTE_ON_READ_STATUSES = frozenset({
    "plan_confirmed", "storyboarding", "quick_storyboarding",
    "waiting_storyboard_confirm", "waiting_quick_storyboard",
    "generating", "video_ready", "composing", "completed", "failed",
})


@router.get("/projects/{pid}")
async def get_project(pid: str, user: str = Depends(get_current_user)):
    project = workflow._owned_project(pid, user)
    # 视频任务终止/进行状态 → 项目状态；回退到上游的状态保持不动（见上面的常量说明）
    if project.status in _RECOMPUTE_ON_READ_STATUSES:
        P.recompute_project_status(project)
    return project.to_dict()


@router.patch("/projects/{pid}")
async def rename_project(pid: str, req: NamePatch, user: str = Depends(get_current_user)):
    project = workflow._owned_project(pid, user)
    if not req.name.strip():
        workflow._err(400, "invalid_name", "名称不能为空")
    project.name = req.name.strip()
    project.dump()
    return {"name": project.name}


@router.delete("/projects/{pid}")
async def delete_project(pid: str, user: str = Depends(get_current_user)):
    project = workflow._owned_project(pid, user)
    if project.status in ("searching_references", "analyzing_references", "planning", "storyboarding", "generating", "composing") or any(
        (task := P.load_any_task(tid)) and task.status in ("generating", "rendering")
        for tid in project.voice_tasks + project.segment_tasks + project.render_tasks
    ):
        workflow._err(409, "project_busy", "项目仍有任务在执行，请完成后再删除")
    project.deleted_at = P._now()
    project.dump()
    return {"deleted": True, "assets_retained": True}


@router.post("/projects/{pid}/retry", status_code=202)
async def retry_project(pid: str, user: str = Depends(get_current_user)):
    project = workflow._owned_project(pid, user)
    if project.status != "failed":
        workflow._err(409, "not_failed", "当前项目无需重试")
    # 该跑哪一步由 workflow.retry_job 决定：有骨架就只重跑搜图，
    # 不会把用户已确认的镜头需求整份重新生成（那会让镜头数对不上）。
    status, job = workflow.retry_job(project)
    project.status = status
    project.interrupted_stage = None
    if job is None:
        project.message = "已恢复，可快速生成分镜"
        project.dump()
        return {"status": project.status}
    project.dump()
    asyncio.create_task(job)
    return {"status": project.status}
