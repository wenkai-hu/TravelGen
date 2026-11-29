# -*- coding: utf-8 -*-
"""Agent 会话历史接口（/api/agent/sessions/*）。

前端把 agent 会话快照（messages + draft + step + picked_model）落库，供侧边栏
「会话历史」罗列与回看整个创作流程。会话记录只读回放，不影响项目/素材库原有的
工作台打开逻辑；项目结果仍按原管线归档进素材库。

- PUT    /api/agent/sessions/{sid}  创建/更新（幂等 upsert）
- PATCH  /api/agent/sessions/{sid}  重命名（只改标题，标记 title_locked）
- GET    /api/agent/sessions        列出当前用户会话（按更新时间倒序）
- GET    /api/agent/sessions/{sid}  读取单条会话（含完整快照）
- DELETE /api/agent/sessions/{sid}  软删除
"""
from __future__ import annotations

import asyncio

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from ...domain import project as P
from ..deps import get_current_user

router = APIRouter(prefix="/agent/sessions", tags=["agent-sessions"])


class SessionUpsertRequest(BaseModel):
    title: str = ""
    status: str = "active"
    project_id: str | None = None
    data: dict = Field(default_factory=dict)


class SessionRenameRequest(BaseModel):
    title: str = Field(..., max_length=200)


def _storage():
    if P.STORAGE is None:
        raise HTTPException(503, detail={"code": "storage_unavailable",
                                         "message": "会话存储未就绪", "detail": ""})
    return P.STORAGE


def _session_or_404(session, message="会话不存在或已删除"):
    if session is None:
        raise HTTPException(404, detail={"code": "session_not_found",
                                         "message": message, "detail": ""})
    return session


@router.put("/{sid}")
async def upsert_session(sid: str, req: SessionUpsertRequest,
                         user: str = Depends(get_current_user)):
    """创建或更新会话快照。JSON 快照较大，放进线程池避免阻塞事件循环。"""
    try:
        return await asyncio.to_thread(
            _storage().upsert_session, user, sid,
            title=req.title, status=req.status,
            project_id=req.project_id, data=req.data)
    except ValueError as exc:
        raise HTTPException(404, detail={"code": "session_not_found",
                                         "message": str(exc), "detail": ""})


@router.patch("/{sid}")
async def rename_session(sid: str, req: SessionRenameRequest,
                         user: str = Depends(get_current_user)):
    """手动重命名会话。只改标题，不触碰快照与最近活动时间。"""
    title = req.title.strip()
    if not title:
        raise HTTPException(400, detail={"code": "invalid_title",
                                         "message": "会话名称不能为空", "detail": ""})
    try:
        session = await asyncio.to_thread(
            _storage().rename_session, user, sid, title)
    except ValueError as exc:
        raise HTTPException(400, detail={"code": "invalid_title",
                                         "message": str(exc), "detail": ""})
    return _session_or_404(session)


@router.get("")
async def list_sessions(user: str = Depends(get_current_user)):
    sessions = await asyncio.to_thread(_storage().list_sessions, user)
    return {"sessions": sessions}


@router.get("/{sid}")
async def get_session(sid: str, user: str = Depends(get_current_user)):
    session = await asyncio.to_thread(_storage().get_session, user, sid)
    return _session_or_404(session)


@router.delete("/{sid}")
async def delete_session(sid: str, user: str = Depends(get_current_user)):
    ok = await asyncio.to_thread(_storage().delete_session, user, sid)
    if not ok:
        raise HTTPException(404, detail={"code": "session_not_found",
                                         "message": "会话不存在或已删除", "detail": ""})
    return {"deleted": True}
