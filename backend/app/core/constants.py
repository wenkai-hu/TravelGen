# -*- coding: utf-8 -*-
"""业务常量与枚举。"""
from __future__ import annotations

SCENE_TYPES = ["城市形象宣传", "景区推荐", "节庆活动推广", "非遗文化传播", "打卡视频", "其他"]
ASPECT_RATIOS = ["9:16", "16:9", "1:1"]
RESOLUTIONS = ["720p", "1080p"]
# 2.0 仅供界面展示；视频生成统一使用 experiments/config.json 里 seedance provider 的
# 模型（doubao-seedance-2-5-260628），pipeline 不会按 video_model 切换模型。
VIDEO_MODELS = ["seedance-2.5", "seedance-2.0"]

# 一次生成最多确认几张参考图。一图一镜，所以这也是镜头数的上限。
# 前端 MAX_SELECTED、ConfirmReferencesRequest 上限、上传端点额度校验都从这里取。
MAX_SELECTED_REFERENCES = 8

# V1 文档 scene_type 英文示例 → 落库中文枚举（TravelGen_v1.md §六 "scenic" 等）
SCENE_TYPE_ALIASES = {
    "scenic": "景区推荐",
    "city": "城市形象宣传",
    "city_image": "城市形象宣传",
    "heritage": "非遗文化传播",
    "intangible_cultural_heritage": "非遗文化传播",
    "festival": "节庆活动推广",
    "check_in": "打卡视频",
    "other": "其他",
}
