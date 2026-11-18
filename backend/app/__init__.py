# -*- coding: utf-8 -*-
"""TravelGen 后端应用包。

分层：
  core      配置 / 常量 / 安全
  db        SQLAlchemy 引擎、ORM 模型与数据仓库
  schemas   Pydantic 请求/响应模型
  domain    领域实体（Project 与各类任务）及聚合查询
  services  业务流程编排（后台协程）
  api       HTTP 接口层（依赖 + 按领域拆分的路由）
  pipeline  生成管线（模型调用、分镜、合成等）
"""
