# -*- coding: utf-8 -*-
"""异步 SQLAlchemy 引擎与会话（MySQL）。"""
from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from ..core.config import db_async_url

engine = create_async_engine(db_async_url(), echo=False, pool_pre_ping=True)
SessionLocal = async_sessionmaker(engine, expire_on_commit=False)


async def get_session() -> AsyncSession:
    """FastAPI 依赖：每请求一个会话，用完自动关闭。"""
    async with SessionLocal() as session:
        yield session


async def init_db() -> None:
    """启动时建表（幂等，表已存在则跳过）。"""
    from . import models  # noqa: F401  确保 ORM 模型注册进 Base.metadata

    async with engine.begin() as conn:
        await conn.run_sync(models.Base.metadata.create_all)
