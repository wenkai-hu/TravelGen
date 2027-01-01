# -*- coding: utf-8 -*-
"""API 层：鉴权依赖与聚合路由。"""
from .deps import get_current_user
from .router import api_router

__all__ = ["api_router", "get_current_user"] # 约束 from api import * 这里的*指代的所有模块
