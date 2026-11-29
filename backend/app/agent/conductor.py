# -*- coding: utf-8 -*-
"""统一编排循环（orchestrator）：任意阶段的一句话进来，模型在跨阶段工具面上决策并行动。

与 loop.py（阶段①）的区别：项目已存在，工具面扩展到「读状态/改卡/回退/推进」，
每轮注入状态摘要。事件流与 loop.py 基本一致，新增 card_updated / rollback。
"""
from __future__ import annotations

import json

from ..pipeline import model_client
from . import prompts, state, tools_v2
from .streaming import stream_chat_events

MAX_STEPS = 12

# 授权闸门的兜底匹配：advance 在「花钱/耗时」阶段（生成镜头、合成成片）必须有明确的推进意图。
PROCEED_HINTS = ("继续", "开始", "生成", "确认", "就这样", "就按", "可以", "好的", "行",
                 "接着", "推进", "下一步", "往下", "往下走", "做吧", "来吧", "合成", "成片",
                 "ok", "go", "yes", "proceed")


def _is_proceed(text: str) -> bool:
    t = (text or "").strip().lower()
    if not t:
        return False
    return any(h in t for h in PROCEED_HINTS)


async def run_agent_chat(provider, project, message: str, step: int, history):
    """编排一次对话回合。history 是本次消息之前的可见对话 [{role, content}]。"""
    if provider is None:
        yield {"type": "answer",
               "text": "（demo 模式）当前没有可用的编排模型配置，无法执行这一步。"}
        yield {"type": "done", "status": "awaiting_input"}
        return

    digest = state.build_digest(project, step)
    msgs = [{"role": "system", "content": prompts.build_conductor_system(digest, step)}]
    for m in (history or []):
        role = m.get("role")
        content = m.get("content")
        if role in ("user", "assistant") and content:
            msgs.append({"role": role, "content": content})
    msgs.append({"role": "user", "content": message})

    proceed = _is_proceed(message)

    for _ in range(MAX_STEPS):
        message_obj = None
        content_parts: list[str] = []
        streamed = False
        try:
            async for ev_type, payload in stream_chat_events(
                    provider, msgs, tools_v2.chat_tools(), content_parts=content_parts):
                if ev_type == "final":
                    message_obj = payload
                    continue
                streamed = True
                if ev_type == "thinking":
                    yield {"type": "thinking", "text": payload}
                else:
                    yield {"type": ev_type}
        except Exception as exc:  # noqa: BLE001
            if not streamed:
                yield {"type": "error", "message": f"模型调用失败：{type(exc).__name__}"}
                yield {"type": "done", "status": "failed"}
                return
            message_obj = {"role": "assistant", "content": "".join(content_parts)}

        if streamed:
            yield {"type": "thinking_end"}

        if message_obj is None:
            yield {"type": "error", "message": "模型调用失败，请稍后重试"}
            yield {"type": "done", "status": "failed"}
            return

        content = (message_obj.get("content") or "").strip()
        tool_calls = message_obj.get("tool_calls") or []

        if not tool_calls:
            # 这一轮没有工具调用：刚流出的其实是最终答复，从思考块挪到正文。
            yield {"type": "promote_answer", "text": content}
            yield {"type": "done", "status": "awaiting_input"}
            return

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

            if name == "advance":
                # 花钱/耗时阶段（生成镜头、合成成片）必须有明确推进意图，否则只提议。
                expensive = step in (6, 7)
                if expensive and not proceed:
                    yield {"type": "tool_result", "name": name, "ok": True,
                           "summary": "需要用户确认后再推进"}
                    msgs.append({"role": "tool", "tool_call_id": tc.get("id", ""),
                                 "name": name,
                                 "content": json.dumps({"proposed": True}, ensure_ascii=False)})
                    terminal = ("proposed", None)
                    continue
                if step in (2, 3, 4, 5, 6, 7):
                    yield {"type": "tool_result", "name": name, "ok": True,
                           "summary": "推进到下一步"}
                    async for ev in tools_v2.run_advance(project, provider, step):
                        yield ev
                    return  # 推进的委托函数已发出最终 done
                yield {"type": "tool_result", "name": name, "ok": False,
                       "summary": "当前阶段不可推进"}
                terminal = ("awaiting_input", None)
                continue

            try:
                result, events, term_status, fields = tools_v2.exec_fast(
                    project, name, args, step)
                ok = True
            except Exception as exc:  # noqa: BLE001
                result, events, term_status, fields = {"error": str(exc)}, [], "awaiting_input", None
                ok = False

            yield {"type": "tool_result", "name": name, "ok": ok,
                   "summary": tools_v2.summarize(name, result, ok)}
            msgs.append({"role": "tool", "tool_call_id": tc.get("id", ""),
                         "name": name, "content": json.dumps(result, ensure_ascii=False)})

            for ev in events:
                yield ev

            if term_status:
                terminal = (term_status, fields)

        if terminal:
            status, fields = terminal
            if status == "proposed":
                yield {"type": "answer",
                       "text": "这一步要开始生成（耗时且可能产生费用），我先不擅自执行。"
                               "你确认的话回我一句「继续」，或直接点卡片上的确认按钮。"}
                yield {"type": "done", "status": "awaiting_input"}
            else:
                yield {"type": "done", "status": status, "fields": fields or {}}
            return

    yield {"type": "error", "message": "思考步骤过多，已自动结束，请继续补充"}
    yield {"type": "done", "status": "awaiting_input"}
