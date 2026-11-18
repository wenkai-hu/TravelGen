# -*- coding: utf-8 -*-
"""BGM 接口：曲库、选曲建议、BGM 确认。"""
from __future__ import annotations

import asyncio

from fastapi import APIRouter, Depends

from ...domain import project as P
from ...pipeline import media_catalog
from ...schemas import MusicSelectionRequest
from ...services import workflow
from ..deps import get_current_user

router = APIRouter(tags=["BGM"])


@router.get("/bgm")
async def get_bgm_catalog(user: str = Depends(get_current_user)):
    return {"tracks": [{key: value for key, value in item.items() if key != "local_path"}
                       for item in media_catalog.bgm_catalog()]}


@router.post("/projects/{pid}/bgm/recommendations", status_code=202)
async def refresh_bgm_recommendations(pid: str, user: str = Depends(get_current_user)):
    project = workflow._owned_project(pid, user)
    workflow._require_storyboard(project)
    project.music = {**(project.music or {}), "recommendation_status": "recommending",
                     "recommendation": None, "warning": None}
    project.dump()
    asyncio.create_task(workflow._run_bgm_recommendations(
        project, project.plan_version, project.storyboard.get("storyboard_version")))
    return {"project_id": pid, "status": "recommending"}


@router.put("/projects/{pid}/bgm")
async def select_bgm(pid: str, req: MusicSelectionRequest,
                     user: str = Depends(get_current_user)):
    project = workflow._owned_project(pid, user)
    if req.explicit_none and req.bgm_id:
        workflow._err(400, "invalid_param", "选择无 BGM 时不能同时提供 bgm_id")
    if not req.explicit_none and not req.bgm_id:
        workflow._err(400, "invalid_param", "请选择 bgm_id，或明确设置 explicit_none=true")
    version = int((project.music or {}).get("version", 0)) + 1
    recommendation = (project.music or {}).get("recommendation")
    recommendation_status = (project.music or {}).get("recommendation_status", "none")
    recommendation_warning = (project.music or {}).get("warning")
    if req.explicit_none:
        project.music = {"status": "explicit_none", "version": version,
                         "recommendation_status": recommendation_status,
                         "recommendation": recommendation,
                         "warning": recommendation_warning,
                         "selected": None}
    else:
        selected = media_catalog.find_bgm(req.bgm_id)
        if not selected:
            workflow._err(404, "bgm_not_found", f"BGM {req.bgm_id} 不存在")
        project.music = {"status": "selected", "version": version,
                         "recommendation_status": recommendation_status,
                         "recommendation": recommendation,
                         "warning": recommendation_warning,
                         "selected": selected}
    workflow._invalidate_render(project)
    P.recompute_project_status(project)
    project.dump()
    public_music = dict(project.music)
    if public_music.get("selected"):
        public_music["selected"] = {key: value for key, value in public_music["selected"].items()
                                    if key != "local_path"}
    return {"project_id": pid, "music": public_music}
