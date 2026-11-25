# -*- coding: utf-8 -*-
"""登录注册接口（/api/auth/*）。

安全策略（默认全开 = 生产行为）：
- 注册必须提供有效邀请码（只存哈希，限量/限时），杜绝开放注册烧 API 配额。
- 注册/登录均按来源 IP（登录额外按用户名）做进程内滑动窗口限流，防刷号与撞库。

本地调试可在 experiments/config.json 的 ``dev`` 段放宽（服务端不受影响）：:

    "dev": {"require_invite": false, "rate_limit": false}

也可以通过环境变量覆盖（优先级最高，1/0 开关）：
    TRAVELGEN_REQUIRE_INVITE=1|0
    TRAVELGEN_RATE_LIMIT=1|0
"""
from __future__ import annotations

import os

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ...core.config import dev_flags
from ...core.ratelimit import RateLimiter
from ...core.security import create_session, hash_invite_code, hash_password, verify_password
from ...db.models import InviteCode, User, utcnow
from ...db.session import get_session

router = APIRouter(prefix="/auth", tags=["登录注册"])

_USERNAME_RE = r"^[\w一-龥.-]{2,50}$"  # 2-50 位：中文/字母/数字/._-

_limiter = RateLimiter()


def _flag(env_name: str, dev_key: str) -> bool:
    """某项安全约束是否启用。

    优先级：环境变量 > config.json 的 dev 段 > 默认启用。
    默认启用保证「配置缺失/出错时仍是安全状态」。
    """
    raw = os.environ.get(env_name)
    if raw is not None and raw.strip() != "":
        return raw.strip().lower() not in ("0", "false", "no", "off")
    dev = dev_flags()
    if dev_key in dev:
        return bool(dev[dev_key])
    return True


def require_invite() -> bool:
    return _flag("TRAVELGEN_REQUIRE_INVITE", "require_invite")


def rate_limit_enabled() -> bool:
    return _flag("TRAVELGEN_RATE_LIMIT", "rate_limit")


class RegisterRequest(BaseModel):
    username: str = Field(..., pattern=_USERNAME_RE)
    password: str = Field(..., min_length=6, max_length=64)
    # 本地调试（免邀请码模式）可以不传；生产模式下缺失等同于邀请码无效。
    invite_code: str | None = Field(default=None, max_length=128)


class LoginRequest(BaseModel):
    username: str
    password: str


def _client_ip(request: Request) -> str:
    return (request.client.host if request.client else "unknown") or "unknown"


async def _consume_invite_code(db: AsyncSession, code: str) -> InviteCode | None:
    """校验并消耗邀请码。无效/过期/用完返回 None；成功则占用一次额度（事务内提交）。"""
    code = (code or "").strip()
    if not code:
        return None
    # FOR UPDATE 行锁：并发抢同一个邀请码时只放行一次，避免超用
    invite = await db.scalar(
        select(InviteCode).where(InviteCode.code_hash == hash_invite_code(code)).with_for_update()
    )
    if invite is None:
        return None
    now = utcnow()
    if invite.expires_at is not None and invite.expires_at < now:
        return None
    if invite.used_count >= invite.max_uses:
        return None
    invite.used_count += 1
    return invite


@router.get("/registration-policy")
async def registration_policy():
    """注册策略（无需鉴权）：前端据此决定注册表单是否强制要求邀请码。

    生产环境 require_invite=true；本地调试可关掉，避免调试时被邀请码挡住。
    """
    return {"require_invite": require_invite(), "rate_limit": rate_limit_enabled()}


@router.post("/register", status_code=201)
async def register(req: RegisterRequest, request: Request, db: AsyncSession = Depends(get_session)):
    ip = _client_ip(request)
    if rate_limit_enabled() and not _limiter.allow(f"reg:{ip}", limit=5, window_seconds=3600):
        raise HTTPException(429, detail={"code": "rate_limited", "message": "注册过于频繁，请稍后再试", "detail": ""})

    username = req.username.strip()
    if await db.scalar(select(User).where(User.username == username)):
        raise HTTPException(409, detail={"code": "username_taken", "message": "用户名已存在", "detail": ""})

    invite = None
    if require_invite():
        invite = await _consume_invite_code(db, req.invite_code or "")
        if invite is None:
            raise HTTPException(400, detail={"code": "invalid_invite_code", "message": "邀请码无效或已用完", "detail": ""})

    user = User(username=username, password_hash=hash_password(req.password))
    db.add(user)
    await db.flush()  # 拿到 user.id 再回填邀请码
    if invite is not None:
        invite.used_by = user.id
        invite.used_at = utcnow()
    await db.commit()
    return {"username": username}


@router.post("/login")
async def login(req: LoginRequest, request: Request, db: AsyncSession = Depends(get_session)):
    ip = _client_ip(request)
    username = req.username.strip()
    # 按用户名防爆破（错密码很快到上限），按 IP 兜底防分布式轮换用户名
    if rate_limit_enabled():
        if not _limiter.allow(f"login_u:{username}", limit=5, window_seconds=900) \
                or not _limiter.allow(f"login_ip:{ip}", limit=30, window_seconds=900):
            raise HTTPException(429, detail={"code": "rate_limited", "message": "登录尝试过于频繁，请稍后再试", "detail": ""})

    user = await db.scalar(select(User).where(User.username == username))
    if not user or not verify_password(req.password, user.password_hash):
        raise HTTPException(401, detail={"code": "bad_credentials", "message": "用户名或密码错误", "detail": ""})

    if rate_limit_enabled():
        _limiter.reset(f"login_u:{username}")  # 登录成功后清掉该用户的失败计数
    token = create_session(user.id)
    return {"token": token, "username": user.username}
