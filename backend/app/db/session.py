# -*- coding: utf-8 -*-
"""异步 SQLAlchemy 引擎与会话（MySQL）。"""
from __future__ import annotations

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from ..core.config import db_async_url

engine = create_async_engine(db_async_url(), echo=False, pool_pre_ping=True)
SessionLocal = async_sessionmaker(engine, expire_on_commit=False)


async def get_session() -> AsyncSession:
    """FastAPI 依赖：每请求一个会话，用完自动关闭。"""
    async with SessionLocal() as session:
        yield session


async def _migrate_library_images(conn) -> None:
    """轻量幂等迁移：给已存在的 library_images 表补 vector 列、放开 user_id 可空。

    create_all 只建缺失的表、不改已有表的列，所以这里显式检查信息表再 ALTER。
    表不存在时直接返回（由 create_all 全量建）。
    """
    try:
        exists = await conn.scalar(text(
            "SELECT COUNT(*) FROM information_schema.tables "
            "WHERE table_schema = DATABASE() AND table_name = 'library_images'"
        ))
        if not exists:
            return
        has_vector = await conn.scalar(text(
            "SELECT COUNT(*) FROM information_schema.columns "
            "WHERE table_schema = DATABASE() AND table_name = 'library_images' "
            "AND column_name = 'vector'"
        ))
        if not has_vector:
            await conn.execute(text(
                "ALTER TABLE library_images ADD COLUMN vector JSON NULL"
            ))
        # 图片向量（多模态直接编码画面），与文本向量并列
        has_visual = await conn.scalar(text(
            "SELECT COUNT(*) FROM information_schema.columns "
            "WHERE table_schema = DATABASE() AND table_name = 'library_images' "
            "AND column_name = 'visual_vector'"
        ))
        if not has_visual:
            await conn.execute(text(
                "ALTER TABLE library_images ADD COLUMN visual_vector JSON NULL"
            ))
        # user_id 需允许 NULL 以承载「系统共享图库」（不属于任何用户）
        user_id_nullable = await conn.scalar(text(
            "SELECT is_nullable FROM information_schema.columns "
            "WHERE table_schema = DATABASE() AND table_name = 'library_images' "
            "AND column_name = 'user_id'"
        ))
        if user_id_nullable and str(user_id_nullable).upper() != "YES":
            await conn.execute(text(
                "ALTER TABLE library_images MODIFY COLUMN user_id INT NULL"
            ))
    except Exception:
        # 迁移失败不应阻断启动；缺列只影响语义召回（自动降级关键词）
        pass


async def _migrate_agent_sessions(conn) -> None:
    """轻量幂等迁移：给已存在的 agent_sessions 表补 title_locked 列。

    create_all 只建缺失的表、不改已有表的列，所以这里显式检查信息表再 ALTER。
    表不存在时直接返回（由 create_all 全量建）。
    """
    try:
        exists = await conn.scalar(text(
            "SELECT COUNT(*) FROM information_schema.tables "
            "WHERE table_schema = DATABASE() AND table_name = 'agent_sessions'"
        ))
        if not exists:
            return
        has_locked = await conn.scalar(text(
            "SELECT COUNT(*) FROM information_schema.columns "
            "WHERE table_schema = DATABASE() AND table_name = 'agent_sessions' "
            "AND column_name = 'title_locked'"
        ))
        if not has_locked:
            await conn.execute(text(
                "ALTER TABLE agent_sessions ADD COLUMN title_locked BOOL NOT NULL DEFAULT 0"
            ))
    except Exception:
        # 迁移失败不应阻断启动；缺列只影响「重命名后不被覆盖」，可再次启动重试
        pass


async def init_db() -> None:
    """启动时建表（幂等，表已存在则跳过），并补齐新增列。"""
    from . import models  # noqa: F401  确保 ORM 模型注册进 Base.metadata

    async with engine.begin() as conn:
        await conn.run_sync(models.Base.metadata.create_all)
        await _migrate_library_images(conn)
        await _migrate_agent_sessions(conn)
