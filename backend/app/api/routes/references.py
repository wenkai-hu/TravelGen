# -*- coding: utf-8 -*-
"""参考图接口：候选查询、上传、确认。"""
from __future__ import annotations

import asyncio
import os

from fastapi import APIRouter, Depends, File, Form, UploadFile

from ...core.constants import MAX_SELECTED_REFERENCES
from ...domain import project as P
from ...pipeline import validate as v
from ...pipeline import visual_rag
from ...schemas import ConfirmReferencesRequest
from ...services import workflow
from ..deps import get_current_user

router = APIRouter(tags=["参考图"])


@router.get("/projects/{pid}/references")
async def get_references(pid: str, user: str = Depends(get_current_user)):
    project = workflow._owned_project(pid, user)
    return {
        "project_id": pid,
        "status": project.status,
        "progress": project.progress,
        "message": project.message,
        "request": project.request,
        "candidates": project.reference_candidates,
        "selected_assets": project.reference_assets,
        "visual_profile": project.visual_profile,
        "reference_version": project.reference_version,
        "draft": project.draft.get("references"),
        # 参考图额度：前端据此提示"还能选几张"，公式只在 validate.py 一处，别在前端复制
        "max_selected": MAX_SELECTED_REFERENCES,
        "duration_cap": v.max_useful_references(project.request.get("duration_s") or 60),
        # 「顺序谁定」跟着项目走，前端据此把开关摆回去。
        "auto_order": bool(project.request.get("auto_order")),
    }


@router.post("/projects/{pid}/reference-uploads")
async def add_reference_source(pid: str,
                               file: UploadFile | None = File(None),
                               url: str | None = Form(None),
                               user: str = Depends(get_current_user)):
    """加一张用户自己的参考图：上传文件，或粘贴远端链接。两者都自动入选、占额度。

    文件在这一步就落盘；链接留到确认时才下载（与搜到的候选走同一套流程）。
    搜图还在跑时也能加：只往 request['assets'] 追加，合并统一走
    _register_user_candidates，不会被搜图任务完成时的整体赋值覆盖。
    """
    project = workflow._owned_project(pid, user)
    workflow._state_guard(project, {"searching_references", "waiting_reference_confirm", "failed"},
                          "添加参考图")
    assets = project.request.setdefault("assets", [])
    if len(assets) >= MAX_SELECTED_REFERENCES:
        workflow._err(400, "quota_exceeded",
                      f"最多 {MAX_SELECTED_REFERENCES} 张参考图，请先移除已添加的")

    link = str(url or "").strip()
    if file is not None and file.filename:
        data = await file.read(visual_rag.MAX_IMAGE_BYTES + 1)
        try:
            asset = await asyncio.to_thread(
                visual_rag.store_upload, pid, data,
                project.request.get("city", ""), project.request.get("location", ""),
                os.path.basename(file.filename))
        except Exception as exc:
            workflow._err(400, "invalid_image", f"{type(exc).__name__}: {exc}")
        image_url = asset["cached_url"]
    elif link.startswith(("http://", "https://")):
        image_url = link
    elif link:
        workflow._err(400, "invalid_param", "图片链接需以 http:// 或 https:// 开头")
    else:
        workflow._err(400, "invalid_param", "请提供要上传的图片文件，或一个图片链接")

    # 到这里之后不再 await：候选池的读改写必须原子
    assets.append({"type": "image", "url": image_url})
    workflow._register_user_candidates(project)
    if project.status == "failed":
        project.status, project.progress = "waiting_reference_confirm", 5
        project.message = f"已用你提供的 {len(assets)} 张参考图继续，请确认"
    project.dump()
    candidate = next(
        (c for c in project.reference_candidates if c.get("image_url") == image_url), None)
    return {
        "project_id": pid,
        "status": project.status,
        "url": image_url,
        "candidate": candidate,
        "provided_count": len(assets),
        "max_selected": MAX_SELECTED_REFERENCES,
    }


@router.post("/projects/{pid}/references/confirm", status_code=202)
async def confirm_references(pid: str, req: ConfirmReferencesRequest,
                             user: str = Depends(get_current_user)):
    project = workflow._owned_project(pid, user)
    workflow._state_guard(project, {"waiting_reference_confirm"}, "确认参考图")
    by_id = {candidate.get("candidate_id"): candidate for candidate in project.reference_candidates}
    ids = list(dict.fromkeys(req.reference_ids))
    unknown = [reference_id for reference_id in ids if reference_id not in by_id]
    if unknown:
        workflow._err(400, "invalid_param", f"参考图不存在: {unknown}")
    selected = [by_id[reference_id] for reference_id in ids]
    # 记在 request 上，分镜阶段（pipeline._storyboard）读它决定用哪一套绑定口径
    project.request["auto_order"] = bool(req.auto_order)
    project.status, project.progress, project.message = "analyzing_references", 7, "正在理解实景参考图"
    project.dump()
    asyncio.create_task(workflow._run_reference_analysis(project, selected))
    return {
        "project_id": pid,
        "status": "analyzing_references",
        "progress": 7,
        "selected_reference_ids": ids,
        "auto_order": bool(req.auto_order),
    }
