# -*- coding: utf-8 -*-
"""登录注册接口（/api/auth/*）。"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ...core.security import create_session, hash_password, verify_password
from ...db.models import User
from ...db.session import get_session

router = APIRouter(prefix="/auth", tags=["登录注册"])

_USERNAME_RE = r"^[\w一-龥.-]{2,50}$"  # 2-50 位：中文/字母/数字/._-


class RegisterRequest(BaseModel):
    username: str = Field(..., pattern=_USERNAME_RE)
    password: str = Field(..., min_length=6, max_length=64)


class LoginRequest(BaseModel):
    username: str
    password: str


@router.post("/register", status_code=201)
async def register(req: RegisterRequest, db: AsyncSession = Depends(get_session)):
    username = req.username.strip()
    if await db.scalar(select(User).where(User.username == username)):
        raise HTTPException(409, detail={"code": "username_taken", "message": "用户名已存在", "detail": ""})
    db.add(User(username=username, password_hash=hash_password(req.password)))
    await db.commit()
    return {"username": username}


@router.post("/login")
async def login(req: LoginRequest, db: AsyncSession = Depends(get_session)):
    user = await db.scalar(select(User).where(User.username == req.username.strip()))
    if not user or not verify_password(req.password, user.password_hash):
        raise HTTPException(401, detail={"code": "bad_credentials", "message": "用户名或密码错误", "detail": ""})
    token = create_session(user.id)
    return {"token": token, "username": user.username}
