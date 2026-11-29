# -*- coding: utf-8 -*-
"""五张表：用户、项目存档、生成任务、文件素材、可复用音色。"""
from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import JSON, DateTime, ForeignKey, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base


def utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


class User(Base):
    """用户表：用户名（唯一）+ 密码哈希 + 注册时间。"""
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    username: Mapped[str] = mapped_column(String(50), unique=True, index=True, nullable=False)
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    created_at: Mapped[datetime | None] = mapped_column(DateTime, default=utcnow, nullable=True)


class InviteCode(Base):
    """邀请码表：注册必须凭有效邀请码。只存哈希，不存明文，可限量/限时。"""
    __tablename__ = "invite_codes"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    code_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True, nullable=False)
    note: Mapped[str] = mapped_column(String(200), default="")
    max_uses: Mapped[int] = mapped_column(default=1)
    used_count: Mapped[int] = mapped_column(default=0)
    used_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    used_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class ProjectRecord(Base):
    __tablename__ = "projects"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    name: Mapped[str] = mapped_column(String(200))
    status: Mapped[str] = mapped_column(String(40), index=True)
    data: Mapped[dict] = mapped_column(JSON)  # 需求、方案、分镜和当前选择的完整存档
    draft: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class TaskRecord(Base):
    __tablename__ = "tasks"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id"), index=True)
    kind: Mapped[str] = mapped_column(String(24))  # voice / segment / render
    status: Mapped[str] = mapped_column(String(24), index=True)
    data: Mapped[dict] = mapped_column(JSON)  # 请求、外部任务信息、各片段结果、错误
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class AssetRecord(Base):
    __tablename__ = "assets"
    __table_args__ = (UniqueConstraint("task_id", "output_key", name="uq_asset_output"),)

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id"), index=True)
    task_id: Mapped[str] = mapped_column(ForeignKey("tasks.id"), index=True)
    kind: Mapped[str] = mapped_column(String(24), index=True)  # shot_video / final_video / voice_audio
    output_key: Mapped[str] = mapped_column(String(100))
    name: Mapped[str] = mapped_column(String(200))
    storage_key: Mapped[str] = mapped_column(String(500))  # 相对 assets/ 的文件路径
    metadata_json: Mapped[dict] = mapped_column("metadata", JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class VoiceRecord(Base):
    __tablename__ = "voices"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    asset_id: Mapped[str] = mapped_column(ForeignKey("assets.id"), unique=True)
    name: Mapped[str] = mapped_column(String(100))
    description: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class AgentSessionRecord(Base):
    """Agent 会话历史：一次 agent 对话的完整流程存档（供用户回看整个创作过程）。

    id 由前端生成（s_ 前缀），user_id 归属当前登录用户；project_id 在会话进入
    项目模式（阶段②）后回填，用于关联项目。data 是一份 JSON 快照：
        {"messages": [...], "draft": {...}, "step": int, "picked_model": str}
    messages 的形状与前端 stores/agentSession.js 的会话状态一致，只读回放时
    直接按同样结构渲染，无需二次转换。
    """
    __tablename__ = "agent_sessions"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    project_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    title: Mapped[str] = mapped_column(String(200), default="")
    # 用户手动重命名过：之后前端自动同步（PUT 快照）不得再把标题改回「第一条用户消息」。
    title_locked: Mapped[bool] = mapped_column(default=False)
    status: Mapped[str] = mapped_column(String(24), default="active", index=True)  # active / completed
    data: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class ImageRecord(Base):
    """图片素材库：独立于项目的可复用图片。

    source 分四档：
        manual  用户手动上传
        partner 摄影/旅游等合作方一键导入
        qianfan 项目调用千帆选图后自动归档
        system  平台预置的初始 RAG 图库（全平台共享，user_id 为 NULL）
    图片本体以内容寻址落盘在 assets/library/images/ 下，数据库只记 storage_key；
    tags / description 由 VLM 入库分析打标（系统图库直接用自带元数据），
    vector 为语义文本的 embedding，供 RAG 召回。
    """
    __tablename__ = "library_images"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    # user_id 为 NULL 表示系统共享图库（不属于任何个人用户，所有账号可召回）
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), index=True, nullable=True)
    source: Mapped[str] = mapped_column(String(24), index=True)  # manual / partner / qianfan / system
    name: Mapped[str] = mapped_column(String(200))
    description: Mapped[str] = mapped_column(Text, default="")
    tags: Mapped[list] = mapped_column(JSON, default=list)  # 语义标签（VLM 打标或系统元数据）
    # 两路向量，召回时融合打分：
    # vector        文本向量（名称+描述+标签），反映"这张图被怎么描述"
    # visual_vector 图片向量（多模态直接编码画面），反映"这张图实际画了什么"
    # 实测图片向量对画面内容区分度更好（库中没有荷叶时，最高分仅 0.28），
    # 所以以图片向量为主、文本向量为辅。
    vector: Mapped[list | None] = mapped_column(JSON, nullable=True)
    visual_vector: Mapped[list | None] = mapped_column(JSON, nullable=True)
    storage_key: Mapped[str] = mapped_column(String(500))    # 相对 assets/ 的文件路径
    metadata_json: Mapped[dict] = mapped_column("metadata", JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
