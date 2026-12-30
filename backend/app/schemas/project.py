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
    video_model: str = "seedance-2.0"
    description: str = ""
    assets: list[Asset] = []
    mode: str = "story"  # "story": 视频 + AI 配音，"quick": 仅视频（无旁白文案与配音）
    language: str = "中文"  # 配音语种：注入旁白文案与 Seedance 提示词，默认中文，支持任意自定义语种


class ConfirmPlanRequest(BaseModel):
    """接口2：用户修改/确认后的旁白文案（TravelGen_v1.md §八）。"""

    copywriting: str


class ConfirmReferencesRequest(BaseModel):
    """用户从服务端搜索候选中确认真实景点图片；确认后才启动 VLM 与 Plan。

    新方式按镜头勾图（shot_references），旧方式扁平勾图（reference_ids）保留兼容。
    """

    shot_references: list["ShotReference"] | None = None
    reference_ids: list[str] | None = None
    # True = 顺序交给模型：确认时不固定「第 N 张配第 N 个镜头」，等生成分镜时
    # 模型再按镜头内容给每个 Shot 挑最合适的一张。此时 reference_ids 只表达「用这几张」。
    auto_order: bool = False


class ShotReference(BaseModel):
    """新方式：一个镜头绑定它选中的候选图。"""

    shot_index: int
    reference_ids: list[str] = Field(min_length=1)


class BriefOutlinePatch(BaseModel):
    """内容骨架里用户可编辑的大纲段落（按 index 定位，只改出现的字段）。"""

    index: int
    section: str | None = None
    title: str | None = None
    content: str | None = None
    duration_s: int | None = None


class BriefShotPatch(BaseModel):
    """内容骨架里用户可编辑的镜头需求（只改出现的字段）。"""

    shot_index: int
    subject: str | None = None
    time_of_day: str | None = None
    shot_size: str | None = None


class BriefStylePatch(BaseModel):
    """内容骨架里用户可编辑的风格卡字段。"""

    tone: str | None = None
    people: str | None = None


class BriefPatch(BaseModel):
    """用户对内容骨架核心字段的修改；后端据此自动对齐其余派生字段。

    confirm=True 表示用户确认骨架，对齐后立即触发按镜头搜图。
    """

    outline: list[BriefOutlinePatch] | None = None
    shots: list[BriefShotPatch] | None = None
    style: BriefStylePatch | None = None
    confirm: bool = False
