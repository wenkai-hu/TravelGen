# -*- coding: utf-8 -*-
"""音色与 BGM 相关请求模型。"""
from __future__ import annotations

from pydantic import BaseModel, Field


class VoiceCandidateRequest(BaseModel):
    """用 Seedance 生成一条可试听、可确认的自定义参考音色。"""

    description: str = Field(..., min_length=2, max_length=300)


class VoiceSelectionRequest(BaseModel):
    """确认预设音色，或确认已经完成的自定义音色任务。"""

    voice_id: str | None = None
    candidate_task_id: str | None = None


class MusicSelectionRequest(BaseModel):
    """确认一首预设 BGM；explicit_none=true 表示明确不要 BGM。"""

    bgm_id: str | None = None
    explicit_none: bool = False
