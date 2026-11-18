# -*- coding: utf-8 -*-
"""项目 / 素材管理相关请求模型。"""
from __future__ import annotations

from pydantic import BaseModel, Field


class NamePatch(BaseModel):
    name: str = Field(min_length=1, max_length=100)


class DraftPatch(BaseModel):
    section: str = Field(pattern=r"^(input|plan|references|storyboard)$")
    data: dict | None = None


class NewDraft(BaseModel):
    request: dict = Field(default_factory=dict)
