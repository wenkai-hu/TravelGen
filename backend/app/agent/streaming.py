# -*- coding: utf-8 -*-
"""编排循环共用的「流式 → 事件」处理：把 reasoning（思考）与 content（正文）拆块。

问题背景：deepseek 系列会同时流式返回 reasoning_content（内部思维链）与 content（正文）。
如果两者都塞进同一个「思考过程」块，那么在无工具调用的收尾（promote_answer）里，
思维链会被一起提升进 answer，导致「思考过程混进正文」。

这里的处理是：reasoning 单独成一个 thinking 块（前端默认折叠、可展开）；content 成为
最后一个 thinking 块，无工具调用时被 promote_answer 提升为正文。于是正文干净、思考折叠。
"""
from __future__ import annotations

from ..pipeline import model_client


async def stream_chat_events(provider, messages, tools, content_parts=None):
    """流式调模型，产出事件元组 ("type", payload)。

    type ∈ {"thinking_start", "thinking", "thinking_end", "final"}：
      - thinking_start/thinking_end：块边界（payload 为 None）
      - thinking：该块的文本增量（payload 为 str）
      - final：完整 assistant 消息（含 tool_calls）

    content_parts 若传入（list），会往里追加正文增量，供调用方在异常兜底时拼接正文。
    """
    reasoning_open = False
    content_open = False
    async for kind, payload in model_client.stream_chat(provider, messages, tools):
        if kind == "final":
            yield "final", payload
            continue
        text = payload if isinstance(payload, str) else ""
        if not text:
            continue
        if kind == "reasoning":
            if content_open:
                yield "thinking_end", None
                content_open = False
            if not reasoning_open:
                reasoning_open = True
                yield "thinking_start", None
            yield "thinking", text
        else:  # content（正文 / 工具调用前的旁白）
            if reasoning_open:
                yield "thinking_end", None
                reasoning_open = False
            if not content_open:
                content_open = True
                yield "thinking_start", None
            if content_parts is not None:
                content_parts.append(text)
            yield "thinking", text
    if reasoning_open:
        yield "thinking_end", None
    if content_open:
        yield "thinking_end", None
