# -*- coding: utf-8 -*-
"""API 层共享依赖（鉴权）。"""
from __future__ import annotations

from fastapi import Depends, Header, HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ..core.security import resolve_session
from ..db.models import User
from ..db.session import get_session


async def get_current_user(
    authorization: str | None = Header(default=None),
    db: AsyncSession = Depends(get_session),
) -> str:
    """鉴权依赖：解析 Authorization: Bearer <token> → 当前用户名。缺失/无效 → 401。

    会话为内存表，服务重启后所有 token 失效，前端需重新登录。
    """
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(401, detail={"code": "not_authenticated", "message": "请先登录", "detail": ""})
    token = authorization.removeprefix("Bearer ").strip()
    user_id = resolve_session(token)
    if user_id is None:
        raise HTTPException(401, detail={"code": "invalid_token", "message": "登录已失效，请重新登录", "detail": ""})
    user = await db.scalar(select(User).where(User.id == user_id))
    if user is None:
        raise HTTPException(401, detail={"code": "invalid_token", "message": "登录已失效，请重新登录", "detail": ""})
    return user.username
