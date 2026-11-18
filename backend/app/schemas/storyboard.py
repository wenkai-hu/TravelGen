# -*- coding: utf-8 -*-
"""分镜 / Shot / Segment 相关请求模型。"""
from __future__ import annotations

from pydantic import BaseModel


class StoryboardRequest(BaseModel):
    """接口3：生成脚本+分镜（plan_id 可选，用于并发安全校验）。"""

    plan_id: str | None = None
    replan: bool = False


class ShotPatch(BaseModel):
    """接口4：修改单个 Shot 的部分字段（只更新出现的字段）。"""

    prompt: str | None = None
    duration_s: int | None = None
    narration: str | None = None
    subject: str | None = None
    background: str | None = None
    shot_size: str | None = None
    camera: dict | None = None
    reference_asset_ids: list[str] | None = None


class SegmentPatch(BaseModel):
    transition_note: str | None = None
