# -*- coding: utf-8 -*-
"""业务常量与枚举。"""
from __future__ import annotations

SCENE_TYPES = ["城市形象宣传", "景区推荐", "节庆活动推广", "非遗文化传播", "打卡视频", "其他"]
ASPECT_RATIOS = ["9:16", "16:9", "1:1"]
RESOLUTIONS = ["720p", "1080p"]
# 视频模型三档，对应 experiments/config.json 的三个 provider：
#   seedance-2.5 → seedance_25（方舟 Agent Plan，doubao-seedance-2-5，支持 1080p）
#   seedance-2.0 → seedance   （通用 API，doubao-seedance-2-0-fast，最高 720p）
#   h3           → h3         （自建 MiniMax H3，最高 720p）
# 切换逻辑见 pipeline.PipelineRunner._video_provider / model_client.load_video_config。
VIDEO_MODELS = ["seedance-2.5", "seedance-2.0", "h3"]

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
