# -*- coding: utf-8 -*-
"""视频生成 / 重新生成相关请求模型。"""
from __future__ import annotations

from pydantic import BaseModel, Field


class GenerateSegmentsRequest(BaseModel):
    """新项目按 Shot 生成；segments 保留给已有项目和旧客户端。"""

    shot_ids: list[int] = Field(default_factory=list)
    segments: list[str] = Field(default_factory=list)
    generate_video: bool = True


class RegenerateShotRequest(BaseModel):
    """接口（§十五）：单 Shot 重新生成。
    reason/keep_style 仅作审计落库，不影响生成（每次调用隔离，只认 prompt）。
    """

    reason: str = ""
    prompt: str | None = None
    keep_style: bool = True


class RegenerateSegmentRequest(BaseModel):
    reason: str = ""
    transition_note: str | None = None
