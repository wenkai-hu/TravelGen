# -*- coding: utf-8 -*-
"""项目 / 素材管理相关请求模型。"""
from __future__ import annotations

from pydantic import BaseModel, Field


class NamePatch(BaseModel):
    name: str = Field(min_length=1, max_length=100)


class ImagePatch(BaseModel):
    """图片元数据修改：只保留地点与描述。

    图片名称与文件名不再由用户维护（卡片直接以地点为标题，未识别则显示「地点未识别」），
    所以这里不提供 name 字段——避免出现改了却没人看的冗余字段。
    VLM 自动识别难免认错地点，用户可手动纠正 place_name。
    """
    description: str | None = Field(default=None, max_length=2000)
    place_name: str | None = Field(default=None, max_length=100)
    city: str | None = Field(default=None, max_length=50)


class ImageIds(BaseModel):
    """批量操作（打包下载 / 批量删除）选中的图片 id 列表。

    上限 200 张：一次打包的图若太多，临时 zip 会占满磁盘、请求也会拖很久；
    200 张已经覆盖「全选一页图库」的常见场景。
    """
    ids: list[str] = Field(min_length=1, max_length=200)


class DraftPatch(BaseModel):
    section: str = Field(pattern=r"^(input|plan|references|storyboard)$")
    data: dict | None = None


class NewDraft(BaseModel):
    request: dict = Field(default_factory=dict)
