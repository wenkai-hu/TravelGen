# -*- coding: utf-8 -*-
"""内容骨架接口：展示核心字段 + 用户修改并自动对齐其余字段。"""
import asyncio

from fastapi import APIRouter, Depends

from ...schemas import BriefPatch
from ...services import workflow
from ..deps import get_current_user

router = APIRouter(tags=["内容骨架"])


@router.get("/projects/{pid}/plan/brief")
async def get_plan_brief(pid: str, user: str = Depends(get_current_user)):
    project = workflow._owned_project(pid, user)
    return {
        "project_id": pid,
        "status": project.status,
        "progress": project.progress,
        "message": project.message,
        **workflow._core_brief(project),
    }


@router.put("/projects/{pid}/plan/brief")
async def update_plan_brief(pid: str, req: BriefPatch, user: str = Depends(get_current_user)):
    project = workflow._owned_project(pid, user)
    workflow._state_guard(project, {"waiting_brief_confirm"}, "确认内容骨架")
    core = workflow.align_brief(project, req)

    if req.confirm:
        project.status, project.progress, project.message = "searching_references", 8, "正在按镜头需求搜图"
        project.dump()
        asyncio.create_task(workflow._run_reference_search(project))
        return {
            "project_id": pid,
            "status": "searching_references",
            "message": "正在按镜头需求搜图",
            "core": core,
        }

    project.dump()
    return {
        "project_id": pid,
        "status": "waiting_brief_confirm",
        "message": "已按你的修改对齐其余字段",
        "core": core,
    }
