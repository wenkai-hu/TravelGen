# -*- coding: utf-8 -*-
"""TravelGen Agent 层：真实 ReAct 架构（工具调用循环 + 流式 + 工作记忆）。

阶段一 brief       — 自然语言需求 → 创作参数（ReAct + 工具调用）
阶段二 plan        — 内容骨架（大纲 / 镜头需求 / 风格）
阶段三 references  — 实景选图
阶段四 copywriting — 旁白文案
阶段五 storyboard  — 分镜 + 音色/BGM
阶段六 render      — 逐镜头生成 + 合成成片
"""
from .conductor import run_agent_chat
from .loop import run_brief_agent
from .references import (
    run_plan_agent,
    run_plan_confirm,
    run_reference_confirm,
    run_reference_search,
)
from .stages import (
    media_payload,
    public_voice_candidates,
    run_copywriting_agent,
    run_copywriting_confirm,
    run_media_confirm,
    run_render,
    run_storyboard_confirm,
)

__all__ = [
    "run_agent_chat",
    "run_brief_agent",
    "run_plan_agent",
    "run_plan_confirm",
    "run_reference_confirm",
    "run_reference_search",
    "run_copywriting_agent",
    "run_copywriting_confirm",
    "run_storyboard_confirm",
    "run_media_confirm",
    "run_render",
    "media_payload",
    "public_voice_candidates",
]
