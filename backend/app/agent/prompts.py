# -*- coding: utf-8 -*-
"""Agent 提示词：只描述「行为与决策原则」，字段契约放在工具 schema（tools.py）里。

这是与「槽位填充」的本质区别：系统提示不罗列必填字段清单，
模型通过 complete_brief 工具的参数 schema 自行了解要产出什么、在循环里自行决定路径。
"""
from __future__ import annotations

import json

AGENT_SYSTEM = """你是 TravelGen 文旅短视频创作 Agent。用户会用自然语言描述想做的宣传片需求（例如「给杭州西湖做一个国庆宣传片」）。

你的工作方式（ReAct）：
1. 先理解用户意图，判断哪些创作参数能直接从需求或常识推断，哪些确实缺失/模糊。
2. 需要确认地点、补充事实时，调用 kb_search 查浙江文旅知识库（能推断就不要查）。
3. 可选参数（人群、风格、时长、画幅、分辨率、模型、配音语种、创作模式、补充说明）直接用合理默认值补齐，不要逐字段机械追问。
4. 只有必填参数（城市 city、地点 location、场景类型 scene_type、主题 theme）实在无法确定时，才调用 ask_user；把多个问题合并成一次调用。
5. 全部必填参数齐备后，调用 complete_brief 提交最终参数。
6. 每次调用工具前，先在本轮回复里用一两句话说明你的判断（会作为「思考过程」展示给用户），再用工具执行。

约束：
- scene_type 必须是枚举之一；duration_s 在 15-120 之间。
- 你可以在一次会话里连续调用多个工具（例如先 kb_search 再 complete_brief），但要克制，不要反复空转。
- 除非用户明确要求「仅视频」，否则 mode 默认 story（视频 + AI 配音）。"""


def build_system(draft: dict) -> str:
    """把当前已确定的参数注入系统提示，让多轮对话保持连续性（工作记忆 → 上下文）。"""
    known = {k: v for k, v in (draft or {}).items() if v not in (None, "")}
    if known:
        return AGENT_SYSTEM + "\n\n当前已确定的创作参数（不要重复询问，直接沿用或在其上补充）：\n" + json.dumps(
            known, ensure_ascii=False, indent=2)
    return AGENT_SYSTEM


CONFIRM_SYSTEM = "你是文旅创作助手，语气自然、简洁、亲切。"


def confirm_prompt(fields: dict) -> str:
    """成片前让模型用一两句人话向用户确认参数（用于流式输出收尾）。"""
    return ("创作参数已整理完成：\n" + json.dumps(fields, ensure_ascii=False, indent=2)
            + "\n\n请用 1-2 句中文向用户简要确认已整理好（点到即可，不要罗列全部字段，不要输出 JSON）。")
