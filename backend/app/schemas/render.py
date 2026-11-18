# -*- coding: utf-8 -*-
"""最终合成 / 混音相关请求模型。"""
from __future__ import annotations

from pydantic import BaseModel, Field


class RenderRequest(BaseModel):
    """拼接 Seedance 原生音视频，并按选择生成 clean/with-BGM 双版本。"""

    segment_ids: list[str] = Field(default_factory=list)


class RenderMixRequest(BaseModel):
    """成片试听后调整原视频声轨与配乐声轨的音量。"""

    video_gain_db: float = Field(0, ge=-60, le=0)
    bgm_gain_db: float = Field(0, ge=-60, le=0)
