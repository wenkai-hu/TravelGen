# -*- coding: utf-8 -*-
"""密码哈希与会话令牌（无第三方依赖）。

- 密码：pbkdf2 加盐哈希（stdlib hashlib）。
- 会话：内存表（服务重启即失效），供 get_current_user 鉴权使用。
"""
from __future__ import annotations

import hashlib
import hmac
import secrets

_PBKDF2_ITER = 100_000

# token -> user_id；单进程内存会话（服务重启后全部失效，需重新登录）
SESSIONS: dict[str, int] = {}


def hash_password(password: str) -> str:
    salt = secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt), _PBKDF2_ITER).hex()
    return f"{_PBKDF2_ITER}${salt}${digest}"


def verify_password(password: str, stored: str) -> bool:
    try:
        iters, salt, digest = stored.split("$")
        calc = hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt), int(iters)).hex()
        return hmac.compare_digest(calc, digest)
    except ValueError:
        return False


def hash_invite_code(code: str) -> str:
    """邀请码做 sha256 哈希后落库，明文只在生成时打印一次。"""
    return hashlib.sha256(code.strip().encode("utf-8")).hexdigest()


def create_session(user_id: int) -> str:
    token = secrets.token_urlsafe(32)
    SESSIONS[token] = user_id
    return token


def resolve_session(token: str) -> int | None:
    return SESSIONS.get(token)
