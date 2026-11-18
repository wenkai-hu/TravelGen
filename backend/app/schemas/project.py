# -*- coding: utf-8 -*-
"""项目创建与创作方案相关请求模型。"""
from __future__ import annotations

from pydantic import BaseModel, Field

from ..core.constants import MAX_SELECTED_REFERENCES


class Asset(BaseModel):
    type: str = "image"
    url: str


class GenerateRequest(BaseModel):
    """输入契约（docs/API_Contract_MVP.md §2 / TravelGen_v1.md §六）。"""

    city: str
    location: str
    scene_type: str
    theme: str
    audience: str = "18-35岁年轻游客"
    style: str = "大气唯美"
    duration_s: int = Field(60, ge=15, le=120)
    aspect_ratio: str = "9:16"
    resolution: str = "1080p"
    video_model: str = "seedance-2.5"
    description: str = ""
    assets: list[Asset] = []
    mode: str = "story"  # "story": 完整故事模式，"quick": 画面先行模式
    has_narration: bool = True


class ConfirmPlanRequest(BaseModel):
    """接口2：用户修改/确认后的旁白文案（TravelGen_v1.md §八）。"""

    copywriting: str


class ConfirmReferencesRequest(BaseModel):
    """用户从服务端搜索候选中确认真实景点图片；确认后才启动 VLM 与 Plan。"""

    reference_ids: list[str] = Field(..., min_length=1, max_length=MAX_SELECTED_REFERENCES)
    # True = 顺序交给模型：确认时不固定「第 N 张配第 N 个镜头」，等生成分镜时
    # 模型再按镜头内容给每个 Shot 挑最合适的一张。此时 reference_ids 只表达「用这几张」。
    auto_order: bool = False
