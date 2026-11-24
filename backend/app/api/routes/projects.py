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


@router.get("/projects/{pid}")
async def get_project(pid: str, user: str = Depends(get_current_user)):
    project = workflow._owned_project(pid, user)
    P.recompute_project_status(project)   # 视频任务终止/进行状态 → 项目状态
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
    stage = project.interrupted_stage
    if stage == "storyboarding" or (project.copywriting and not project.storyboard.get("scenes")):
        project.status = "storyboarding"
        job = workflow._run_storyboard(project)
    elif stage in ("planning", "copywriting") or project.reference_assets:
        if project.request.get("mode") == "quick":
            project.status = "waiting_quick_storyboard"
            project.message = "已恢复，可快速生成分镜"
            project.interrupted_stage = None
            project.dump()
            return {"status": project.status}
        project.status = "copywriting"
        job = workflow._run_copywriting(project)
    elif stage == "planning_brief" or (
        (project.planning or {}).get("shot_wishlist") and not project.reference_candidates
    ):
        project.status = "planning_brief"
        job = workflow._run_plan_brief(project)
    else:
        project.status = "searching_references"
        job = workflow._run_reference_search(project)
    project.interrupted_stage = None
    project.dump()
    asyncio.create_task(job)
    return {"status": project.status}
