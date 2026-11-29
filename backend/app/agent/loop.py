# -*- coding: utf-8 -*-
"""ReAct 控制循环：调模型 → 观察工具调用 → 执行 → 回填 → 循环，直到完成或问用户。

产出是事件流（async generator），每个事件是一个 dict，SSE 层直接序列化成 data: 行。
事件类型：
  thinking_start — 开始一段思考（前端创建「思考过程」块，进入 running 态）
  thinking       — 思考文本增量（流式，前端追加到当前思考块）
  thinking_end   — 思考块结束（前端把 running 态改为完成）
  tool_call      — 模型声明要调工具（含参数）
  tool_result    — 工具执行结果摘要
  answer         — 面向用户的回复增量（流式）
  question       — agent 通过 ask_user 中断，向用户提问
  done           — 终止（status: completed | awaiting_input | failed）
  error          — 出错提示（可继续）
"""
from __future__ import annotations

import asyncio
import json

from ..pipeline import model_client
from . import prompts, tools

MAX_STEPS = 8


async def run_brief_agent(provider, user_messages, draft):
    """user_messages: 前端传来的可见对话 [{role, content}]；draft: 已确认的部分参数。"""
    if provider is None:
        async for event in _demo(user_messages, draft):
            yield event
        return
    async for event in _real(provider, user_messages, draft):
        yield event


# ---- 真实模式：流式工具调用循环 ----

async def _real(provider, user_messages, draft):
    fields = dict(draft or {})
    msgs = [{"role": "system", "content": prompts.build_system(fields)}]
    msgs += [
        {"role": m.get("role", "user"), "content": m.get("content", "")}
        for m in (user_messages or [])
        if m.get("content")
    ]

    for _ in range(MAX_STEPS):
        message = None
        buffer: list[str] = []
        streamed = False
        try:
            async for kind, payload in model_client.stream_chat(provider, msgs, tools.TOOLS):
                if kind == "final":
                    message = payload
                    continue
                if not streamed:
                    streamed = True
                    yield {"type": "thinking_start"}
                text = payload if isinstance(payload, str) else ""
                if not text:
                    continue
                # reasoning_content 与正文都进「思考过程」：一轮里工具调用之前的叙述
                # 对用户就是 agent 的推理过程。
                buffer.append(text)
                yield {"type": "thinking", "text": text}
        except Exception as exc:  # noqa: BLE001
            if not streamed:
                yield {"type": "error", "message": f"模型调用失败：{type(exc).__name__}"}
                yield {"type": "done", "status": "failed", "fields": fields}
                return
            message = {"role": "assistant", "content": "".join(buffer)}

        if streamed:
            yield {"type": "thinking_end"}

        if message is None:
            yield {"type": "error", "message": "模型调用失败，请稍后重试"}
            yield {"type": "done", "status": "failed", "fields": fields}
            return

        content = (message.get("content") or "").strip()
        tool_calls = message.get("tool_calls") or []

        if not tool_calls:
            # 这一轮没有工具调用：刚才流出去的其实是最终答复，不是思考。
            # 让前端把该段文本从「思考过程」挪到答复气泡。
            yield {"type": "promote_answer", "text": content}
            yield {"type": "done", "status": "awaiting_input", "fields": fields}
            return

        # 把 assistant 的工具调用消息写回上下文
        msgs.append({"role": "assistant", "content": content or None, "tool_calls": tool_calls})

        terminal = None
        for tc in tool_calls:
            fn = tc.get("function") or {}
            name = fn.get("name", "")
            try:
                args = json.loads(fn.get("arguments") or "{}")
            except json.JSONDecodeError:
                args = {}
            yield {"type": "tool_call", "name": name, "arguments": args}

            result, ok = tools.execute_tool(name, args)
            yield {"type": "tool_result", "name": name, "ok": ok,
                   "summary": tools.summarize_tool(name, result, ok)}
            msgs.append({"role": "tool", "tool_call_id": tc.get("id", ""),
                         "name": name, "content": json.dumps(result, ensure_ascii=False)})

            if name == "ask_user":
                questions = _enrich_questions(args.get("questions") or [])
                yield {"type": "question", "questions": questions}
                terminal = ("awaiting_input", fields)
            elif name == "complete_brief":
                fields = tools.merge_fields(fields, args)
                missing = tools.missing_required(fields)
                if missing:
                    questions = _missing_questions(missing)
                    yield {"type": "question", "questions": questions}
                    terminal = ("awaiting_input", fields)
                else:
                    async for event in _stream_confirmation(provider, fields):
                        yield event
                    terminal = ("completed", fields)

        if terminal:
            status, out_fields = terminal
            yield {"type": "done", "status": status, "fields": out_fields}
            return

    yield {"type": "error", "message": "思考步骤过多，已自动结束，请继续补充需求"}
    yield {"type": "done", "status": "awaiting_input", "fields": fields}


async def _stream_confirmation(provider, fields):
    """complete_brief 成功后，用一次流式调用生成简短确认语（保证「流式输出」）。"""
    msgs = [{"role": "system", "content": prompts.CONFIRM_SYSTEM},
            {"role": "user", "content": prompts.confirm_prompt(fields)}]
    try:
        async for kind, text in model_client.call_model_stream(provider, msgs):
            if kind == "content":
                yield {"type": "answer", "text": text}
    except Exception:
        # 确认语生成失败不阻塞：回退固定话术
        yield {"type": "answer",
               "text": "已根据你的需求整理好创作参数，请在下方面板确认。"}


def _enrich_questions(questions):
    out = []
    for q in questions:
        if not isinstance(q, dict):
            continue
        q = dict(q)
        field = q.get("field")
        if field in tools.OPTION_HINTS and not q.get("options"):
            q["options"] = tools.OPTION_HINTS[field]
        out.append(q)
    return out


def _missing_questions(missing):
    """必填项缺失时的回退提问：用中文名 + 贴近场景的问法，并带上可选项。"""
    out = []
    for field in missing:
        question = tools.QUESTION_HINTS.get(
            field, f"还需要确定「{tools.FIELD_LABELS.get(field, field)}」，请问你的想法是？")
        item = {"field": field, "question": question}
        if field in tools.OPTION_HINTS:
            item["options"] = tools.OPTION_HINTS[field]
        out.append(item)
    return out


# ---- Demo 模式：无模型 key 时走规则回放，保证前端可无 Key 联调 ----

def _extract(text: str) -> dict:
    """简单规则抽取，仅用于 demo（无 key）联调，不代表真实 agent 能力。"""
    t = text or ""
    out = {}
    city_map = {"杭州": "杭州", "西湖": "杭州", "宁波": "宁波", "温州": "温州",
                "绍兴": "绍兴", "金华": "金华", "嘉兴": "嘉兴", "舟山": "舟山"}
    for k, v in city_map.items():
        if k in t:
            out["city"] = v
            break
    for loc in ("西湖", "雷峰塔", "灵隐寺", "千岛湖", "西溪", "乌镇", "普陀山"):
        if loc in t:
            out["location"] = loc
            break
    if "国庆" in t or "节庆" in t or "中秋" in t:
        out["scene_type"] = "节庆活动推广"
    elif "非遗" in t:
        out["scene_type"] = "非遗文化传播"
    elif "景区" in t or "推荐" in t:
        out["scene_type"] = "景区推荐"
    elif "城市" in t or "形象" in t:
        out["scene_type"] = "城市形象宣传"
    elif "打卡" in t:
        out["scene_type"] = "打卡视频"
    for style in ("大气唯美", "国风古韵", "青春活力", "文艺清新", "水墨诗意", "赛博未来"):
        if style in t:
            out["style"] = style
    out["theme"] = t.strip()[:40] or "宣传片"
    return out


async def _demo(user_messages, draft):
    last = next((m.get("content", "") for m in reversed(user_messages or [])
                 if m.get("role") == "user"), "")
    extracted = _extract(last)
    fields = tools.merge_fields(draft, extracted)

    yield {"type": "thinking_start"}
    for piece in ("【demo】无模型 Key，", "用规则回放演示 agent 事件流。"):
        yield {"type": "thinking", "text": piece}
        await asyncio.sleep(0.05)
    yield {"type": "thinking_end"}
    yield {"type": "tool_call", "name": "kb_search", "arguments": {"query": fields.get("location", "")}}
    yield {"type": "tool_result", "name": "kb_search", "ok": True, "summary": "演示：跳过真实检索"}

    missing = tools.missing_required(fields)
    if missing:
        yield {"type": "question", "questions": _missing_questions(missing)}
        yield {"type": "done", "status": "awaiting_input", "fields": fields}
        return

    yield {"type": "tool_call", "name": "complete_brief", "arguments": fields}
    yield {"type": "tool_result", "name": "complete_brief", "ok": True, "summary": "参数已提交"}
    answer = "已根据你的需求整理好创作参数（demo 模式），请在下方确认。"
    for i in range(0, len(answer), 6):
        yield {"type": "answer", "text": answer[i:i + 6]}
        await asyncio.sleep(0.02)
    yield {"type": "done", "status": "completed", "fields": fields}
