# -*- coding: utf-8 -*-
"""Agent 工具面：工具 JSON Schema + 执行器。

字段契约（哪些字段、枚举、范围、必选）只存在这里 —— 模型通过 complete_brief 的
parameters 自行了解，系统提示里不写死。这是「真 agent」与「槽位填充」的分界。
"""
from __future__ import annotations

import asyncio
import json

from ..core import constants
from ..pipeline import kb, web_search

# complete_brief 的参数 schema 直接对齐 GenerateRequest（schemas/project.py）
COMPLETE_BRIEF_SCHEMA = {
    "type": "object",
    "properties": {
        "city": {"type": "string", "description": "城市，如「杭州」"},
        "location": {"type": "string", "description": "景点/地点，如「西湖」"},
        "scene_type": {"type": "string", "enum": constants.SCENE_TYPES, "description": "场景类型"},
        "theme": {"type": "string", "description": "传播主题"},
        "audience": {"type": "string", "description": "目标人群，默认「18-35岁年轻游客」"},
        "style": {"type": "string", "description": "视频风格，默认「大气唯美」"},
        "duration_s": {"type": "integer", "minimum": 15, "maximum": 120, "description": "时长（秒）"},
        "aspect_ratio": {"type": "string", "enum": constants.ASPECT_RATIOS, "description": "画幅"},
        "resolution": {"type": "string", "enum": constants.RESOLUTIONS, "description": "分辨率"},
        "video_model": {"type": "string", "enum": constants.VIDEO_MODELS, "description": "视频模型"},
        "description": {"type": "string", "description": "补充说明（可选）"},
        "mode": {"type": "string", "enum": ["story", "quick"],
                 "description": "story=视频+AI配音，quick=仅视频"},
        "language": {"type": "string", "description": "配音语种，默认「中文」"},
    },
    "required": ["city", "location", "scene_type", "theme"],
}


TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "kb_search",
            "description": "检索浙江文旅知识库（本地、只覆盖十几个常见地标），用于确认/消歧地点、补充事实素材。查不到时改用 web_search。",
            "parameters": {
                "type": "object",
                "properties": {"query": {"type": "string", "description": "检索关键词"}},
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "web_search",
            "description": (
                "联网搜索真实网络信息（走豆包搜索），用于本地知识库查不到的地点、"
                "小众景点、最新活动与时效性事实。使用前先 kb_search；kb_search 无匹配时改用本工具。"
                "返回标题、链接与摘要，结论要基于这些结果，不要编造；"
                "若返回「不可用/额度用尽」，如实告诉用户，不要假装搜过。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "搜索关键词，带上城市/景点名更准，如「杭州西湖 绿水芙蓉亭」"},
                    "top_k": {"type": "integer", "minimum": 1, "maximum": 10,
                              "description": "返回条数，默认 5"},
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "ask_user",
            "description": "当必填信息（city/location/scene_type/theme）缺失或模糊、无法从需求推断时，向用户提问；把多个问题合并成一次调用。",
            "parameters": {
                "type": "object",
                "properties": {
                    "questions": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "field": {"type": "string", "description": "对应 complete_brief 的字段名"},
                                "question": {"type": "string", "description": "问用户的话"},
                                "options": {"type": "array", "items": {"type": "string"},
                                            "description": "可选枚举选项（有则给）"},
                            },
                            "required": ["field", "question"],
                        },
                    },
                },
                "required": ["questions"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "complete_brief",
            "description": "所有必填参数齐备后调用，提交最终创作参数。",
            "parameters": COMPLETE_BRIEF_SCHEMA,
        },
    },
]

# 字段 → 中文名（回退提问与前端展示共用，避免把字段 key 直接抛给用户）
FIELD_LABELS = {
    "city": "城市",
    "location": "地点",
    "scene_type": "场景类型",
    "theme": "主题",
    "audience": "目标人群",
    "style": "视频风格",
    "duration_s": "视频时长",
    "aspect_ratio": "画幅",
    "resolution": "分辨率",
    "video_model": "视频模型",
    "description": "补充说明",
    "mode": "创作模式",
    "language": "配音语种",
}

# 已知枚举字段 → 前端可用的选项（问到时给出快捷选项）
OPTION_HINTS = {
    "scene_type": constants.SCENE_TYPES,
    "aspect_ratio": constants.ASPECT_RATIOS,
    "resolution": constants.RESOLUTIONS,
    "video_model": constants.VIDEO_MODELS,
    "mode": ["story", "quick"],
    "duration_s": ["15", "30", "60", "90", "120"],
}

# 各字段的追问话术（比统一模板更自然）
QUESTION_HINTS = {
    "city": "想拍哪座城市？",
    "location": "想拍哪个景点？",
    "scene_type": "这条片子属于哪种类型？",
    "theme": "想突出什么主题？",
}

DEFAULTS = {
    "audience": "18-35岁年轻游客",
    "style": "大气唯美",
    "duration_s": 60,
    "aspect_ratio": "9:16",
    "resolution": "1080p",
    "video_model": "seedance-2.5",
    "description": "",
    "mode": "story",
    "language": "中文",
}

REQUIRED = ["city", "location", "scene_type", "theme"]


def _kb_hits(args: dict) -> dict:
    query = str(args.get("query") or "").strip()
    if not query:
        return {"hits": [], "note": "查询为空"}
    entries = kb.search(query, top_k=3)
    hits = []
    for e in entries:
        hits.append({
            "name": e.get("name", ""),
            "city": e.get("city", ""),
            "category": e.get("category", ""),
            "facts": (e.get("facts") or [])[:3],
        })
    return {"hits": hits, "note": "" if hits else "知识库无匹配"}


def _web_hits(args: dict) -> tuple[dict, bool]:
    """联网检索。成功返回结果列表；不可用时 ok=False，让模型如实说明而不是编造。"""
    query = str(args.get("query") or "").strip()
    try:
        top_k = int(args.get("top_k") or web_search.DEFAULT_TOP_K)
    except (TypeError, ValueError):
        top_k = web_search.DEFAULT_TOP_K
    payload = web_search.search(query, top_k=max(1, min(10, top_k)))
    if payload.get("error"):
        return {"query": payload.get("query", query), "results": [],
                "error": payload["error"]}, False
    return {"query": payload["query"], "provider": payload["provider"],
            "results": payload["results"],
            "note": "" if payload["results"] else "未检索到相关结果"}, True


def execute_tool(name: str, args: dict) -> tuple[dict, bool]:
    """执行工具，返回 (result, ok)。result 会作为 tool 消息回传模型。"""
    if name == "kb_search":
        return _kb_hits(args), True
    if name == "web_search":
        return _web_hits(args)
    if name == "ask_user":
        return {"acknowledged": True, "questions": args.get("questions") or []}, True
    if name == "complete_brief":
        return {"accepted": True}, True
    return {"error": f"未知工具: {name}"}, False


async def execute_tool_async(name: str, args: dict) -> tuple[dict, bool]:
    """异步执行工具：联网检索是同步网络调用，必须走线程池，否则会卡住事件循环。"""
    if name == "web_search":
        return await asyncio.to_thread(execute_tool, name, args)
    return execute_tool(name, args)


def summarize_tool(name: str, result: dict, ok: bool) -> str:
    """给前端看的简短工具结果摘要（不回传模型）。"""
    if not ok:
        return str(result.get("error") or "工具执行失败")
    if name == "kb_search":
        hits = result.get("hits") or []
        if not hits:
            return result.get("note") or "知识库无匹配"
        names = "、".join(h["name"] for h in hits[:3])
        return f"命中 {len(hits)} 条：{names}"
    if name == "web_search":
        results = result.get("results") or []
        if not results:
            return result.get("note") or "未检索到相关结果"
        titles = "、".join((item.get("title") or "")[:18] for item in results[:3])
        return f"联网命中 {len(results)} 条：{titles}"
    if name == "ask_user":
        return f"提出 {len(result.get('questions') or [])} 个问题"
    if name == "complete_brief":
        return "参数已提交"
    return "完成"


def merge_fields(draft: dict, args: dict) -> dict:
    """默认值 → 已确认草稿 → 本轮 complete_brief 参数，后者覆盖前者。"""
    merged = dict(DEFAULTS)
    merged.update({k: v for k, v in (draft or {}).items() if v not in (None, "")})
    merged.update({k: v for k, v in (args or {}).items() if v not in (None, "")})
    return merged


def missing_required(fields: dict) -> list[str]:
    return [f for f in REQUIRED if not str(fields.get(f) or "").strip()]
