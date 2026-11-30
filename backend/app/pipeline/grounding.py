# -*- coding: utf-8 -*-
"""事实来源聚合：本地知识库 + 豆包搜索（未开通/额度耗尽时如实降级）。

背景：工作台主线的文本阶段此前只有「旁白文案」喂了 16 条本地知识库，内容骨架阶段
（Director / Planner）连知识库都没喂，等于纯靠模型参数知识；小众景点（西湖「绿水芙蓉亭」）
既不在库里也上不了网，写出来就容易编造。

这里把「事实来源」统一成一份可注入提示词的文本：
1. 先查本地 kb（同步、免费、只覆盖十几个地标）；
2. kb 没命中时，用豆包搜索补一段带来源的外部事实（见 web_search.py）；
3. 两者都没有 —— 明确注入「禁止编造具体数据/典故/年代」的约束，让模型退到常识与画面，
   而不是自由发挥。

调用方：PipelineRunner._planning（内容骨架）、_copywriting（旁白文案）。
两条阶段用的是同一句 query，命中 web_search 的进程内缓存，不会重复计费。
"""
from __future__ import annotations

import asyncio

from . import kb, web_search

# 一份「没有事实来源」时注入的硬约束：宁可写得朴素，也不许编造。
NO_FACT_RULE = (
    "（该地点没有可用的资料：本地知识库无条目、联网搜索不可用。"
    "只能使用常识与画面可见内容；禁止编造具体数据、典故、年代、门票、开放时间与位置细节，"
    "拿不准的表述用「据了解」「据说」或直接不写。）"
)


def _kb_facts(req: dict) -> tuple[list[str], str]:
    """查本地知识库，返回 (命中条目名列表, 拼好的事实文本)。"""
    lines: list[str] = []
    names: list[str] = []
    seen: set[str] = set()
    for keyword in (req.get("location"), req.get("city"), req.get("theme")):
        keyword = str(keyword or "").strip()
        if not keyword:
            continue
        for entry in kb.search(keyword, 3):
            entry_id = str(entry.get("id") or entry.get("name") or "")
            if entry_id in seen:
                continue
            seen.add(entry_id)
            names.append(str(entry.get("name") or ""))
            header = f"【{entry.get('name', '')}】（{entry.get('city', '')}/{entry.get('category', '')}）"
            lines.append(header)
            lines.extend(f"- {fact}" for fact in (entry.get("facts") or [])[:6])
    return names, "\n".join(lines)


def _web_query(req: dict) -> str:
    parts = [str(req.get("city") or "").strip(),
             str(req.get("location") or "").strip(),
             str(req.get("theme") or "").strip()]
    return " ".join(part for part in parts if part)


def _format_web(payload: dict) -> str:
    lines = []
    for item in payload.get("results") or []:
        title = str(item.get("title") or "").strip()
        snippet = str(item.get("snippet") or "").strip().replace("\n", " ")
        url = str(item.get("url") or "").strip()
        if not (title or snippet):
            continue
        line = f"- {title}：{snippet[:220]}"
        if url:
            line += f"（来源：{url}）"
        lines.append(line)
    return "\n".join(lines)


async def facts_for(req: dict, *, use_web: bool = True) -> dict:
    """聚合事实来源，供提示词注入。

    返回 {text, kb_names, web_used, web_error, has_facts}：
    - text 永远非空（没有来源时是 NO_FACT_RULE 那段硬约束）；
    - web_used 表示这次是否真的用上了联网结果；
    - web_error 记录联网不可用的原因（未开通/关闭/超时），方便调用方记日志。
    """
    req = req or {}
    kb_names, kb_text = _kb_facts(req)

    web_text = ""
    web_error = ""
    if not kb_names and use_web and not web_search.web_disabled():
        query = _web_query(req)
        if query:
            try:
                payload = await asyncio.to_thread(web_search.search, query, 3)
            except Exception as exc:  # noqa: BLE001 —— 事实来源是增强能力，失败不能阻断生成
                payload = {"available": False, "error": f"{type(exc).__name__}: {exc}",
                           "results": []}
            if payload.get("available"):
                web_text = _format_web(payload)
            else:
                web_error = str(payload.get("error") or "")

    blocks = []
    if kb_text:
        blocks.append("【本地知识库（可选择性使用）】\n" + kb_text)
    if web_text:
        blocks.append("【联网检索结果（外部来源，引用时注意时效与权威性）】\n" + web_text)
    if blocks:
        return {"text": "\n\n".join(blocks), "kb_names": kb_names,
                "web_used": bool(web_text), "web_error": web_error, "has_facts": True}
    return {"text": NO_FACT_RULE, "kb_names": [], "web_used": False,
            "web_error": web_error, "has_facts": False}
