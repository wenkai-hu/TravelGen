# -*- coding: utf-8 -*-
"""Agent 编排者工具面 v2：跨阶段「读状态 / 改卡 / 回退 / 推进」的工具 schema 与执行器。

设计原则：
- 全部包装现有确定性函数（workflow.align_brief、stages._apply_*、references.run_*），
  模型只做「决策」，执行仍走同一套状态机与作废逻辑，不与按钮路径产生两套语义。
- 改卡 = 立即应用 + 重新出卡（card_updated），卡片保持可编辑，用户再用确认按钮/对话推进。
- 花钱/耗时动作（advance → 生成镜头 / 合成）由 conductor 的授权闸门挡着，不在这里硬编码。
"""
from __future__ import annotations

import json

from ..domain import project as P
from ..pipeline import kb
from ..schemas import BriefPatch
from ..services import workflow
from . import state
from .references import _group_candidates, _plan_payload, run_plan_confirm, run_reference_confirm
from .stages import (
    _apply_bgm,
    _apply_copywriting,
    _apply_shot_patches,
    _apply_voice,
    _copywriting_payload,
    _storyboard_payload,
    media_payload,
    resolve_voice,
    run_copywriting_confirm,
    run_media_confirm,
    run_render,
    run_storyboard_confirm,
)
from .tools import TOOLS, _kb_hits

# ── 工具 schema ──────────────────────────────────────────────
# 只新增「跨阶段」工具；阶段① 的 kb_search / ask_user 直接复用 tools.TOOLS。
SCHEMAS = {
    "read_state": {
        "type": "function",
        "function": {
            "name": "read_state",
            "description": "读取当前项目状态或某张卡的完整内容。card 取值：params / plan / references / copywriting / storyboard / media / segments；不传 card 时返回状态摘要。改卡、回答「某张卡里写了什么」之前都应先读，不要凭空编造。",
            "parameters": {
                "type": "object",
                "properties": {"card": {"type": "string", "description": "要读的卡，可省略"}},
            },
        },
    },
    "edit_plan": {
        "type": "function",
        "function": {
            "name": "edit_plan",
            "description": "按用户要求修改「内容骨架」卡（大纲/镜头需求/视觉风格）。只改用户要求的部分，改完自动重新输出这张卡。",
            "parameters": {
                "type": "object",
                "properties": {
                    "outline": {"type": "array", "items": {"type": "object"},
                                "description": "大纲分段（含 index/title/content/duration_s），只传要改的分段"},
                    "shots": {"type": "array", "items": {"type": "object"},
                              "description": "镜头需求（含 shot_index/subject/shot_size/time_of_day）"},
                    "style": {"type": "object", "properties": {"tone": {"type": "string"}, "people": {"type": "string"}}},
                },
            },
        },
    },
    "edit_copywriting": {
        "type": "function",
        "function": {
            "name": "edit_copywriting",
            "description": "按用户要求重写/修改「旁白文案」卡。text 是改完后的完整文案（保留【0-15s】这种时间戳段落格式）。",
            "parameters": {
                "type": "object",
                "properties": {"text": {"type": "string", "description": "改完后的完整旁白文案"}},
                "required": ["text"],
            },
        },
    },
    "edit_storyboard": {
        "type": "function",
        "function": {
            "name": "edit_storyboard",
            "description": "按用户要求修改「分镜表」卡的镜头（画面提示词/旁白/时长）。shots 只传要改的镜头（含 shot_id 定位）。",
            "parameters": {
                "type": "object",
                "properties": {
                    "shots": {"type": "array", "items": {"type": "object"},
                              "description": "要改的镜头补丁（含 shot_id + prompt/narration/duration_s）"},
                },
                "required": ["shots"],
            },
        },
    },
    "edit_media": {
        "type": "function",
        "function": {
            "name": "edit_media",
            "description": "按用户要求选择/更换「音色与配乐」卡的音色或背景音乐。voice_id 从 read_state(media) 的结果里取；不要配乐时传 explicit_none=true。",
            "parameters": {
                "type": "object",
                "properties": {
                    "voice_id": {"type": "string", "description": "音色 voice_id，可省略（不改音色就不传）"},
                    "bgm_id": {"type": "string", "description": "背景音乐 bgm_id，可省略"},
                    "explicit_none": {"type": "boolean", "description": "true 表示不要背景音乐"},
                },
            },
        },
    },
    "rollback_to": {
        "type": "function",
        "function": {
            "name": "rollback_to",
            "description": "按用户要求回退到之前的某个阶段重新做，下游内容会作废。stage 取值：2=内容骨架 3=实景选图 4=旁白文案 5=分镜 6=音色配乐。",
            "parameters": {
                "type": "object",
                "properties": {"stage": {"type": "integer", "enum": [2, 3, 4, 5, 6],
                                          "description": "要回退到的阶段"}},
                "required": ["stage"],
            },
        },
    },
    "advance": {
        "type": "function",
        "function": {
            "name": "advance",
            "description": "推进到下一步（搜图/分析画面/拆分镜/生成镜头/合成成片）。只有用户明确表达「继续/确认/开始生成」等推进意图时才调用。",
            "parameters": {"type": "object", "properties": {}},
        },
    },
}


def chat_tools() -> list[dict]:
    """编排者循环用的完整工具面：阶段①的知识库/提问 + 跨阶段的新工具。

    不包含 complete_brief（那是阶段①创建项目专用的）。
    """
    base = [t for t in TOOLS if t["function"]["name"] in ("kb_search", "ask_user")]
    return base + list(SCHEMAS.values())


# ── 改卡执行器（同步：应用 + 产出 card_updated 事件） ──────────

def apply_edit_plan(project, args: dict) -> list[dict]:
    patch = BriefPatch(
        outline=[{**o, "index": o.get("index", i)}
                 for i, o in enumerate(args.get("outline") or [])] or None,
        shots=list(args.get("shots") or []) or None,
        style=args.get("style") or None,
    )
    workflow.align_brief(project, patch)
    project.dump()
    payload = _plan_payload(project)
    return [{"type": "card_updated", "card": "plan",
             "summary": str(args.get("_summary") or "已按你的要求修改内容骨架"),
             "changed": ["outline", "shots", "style"], **payload}]


def apply_edit_copywriting(project, args: dict) -> list[dict]:
    text = str(args.get("text") or "").strip()
    if not text:
        raise ValueError("文案不能为空")
    _apply_copywriting(project, text)
    payload = _copywriting_payload(project)
    return [{"type": "card_updated", "card": "copywriting",
             "summary": str(args.get("_summary") or "已按你的要求修改旁白文案"),
             "changed": ["text"], **payload}]


def apply_edit_storyboard(project, args: dict) -> list[dict]:
    shots_patch = list(args.get("shots") or [])
    if shots_patch:
        _apply_shot_patches(project, shots_patch)
    else:
        project.status, project.progress = "waiting_storyboard_confirm", 40
        project.message = "分镜已修改，需要重新生成镜头"
        project.dump()
    payload = _storyboard_payload(project)
    return [{"type": "card_updated", "card": "storyboard",
             "summary": str(args.get("_summary") or "已按你的要求修改分镜"),
             "changed": ["shots"], **payload}]


def apply_edit_media(project, args: dict) -> list[dict]:
    changed = []
    if args.get("voice_id"):
        _apply_voice(project, resolve_voice(project, args["voice_id"]))
        changed.append("voice")
    if args.get("bgm_id") or args.get("explicit_none"):
        _apply_bgm(project, args.get("bgm_id"), bool(args.get("explicit_none")))
        changed.append("bgm")
    if not changed:
        raise ValueError("没有给出要改的音色或配乐")
    payload = media_payload(project)
    return [{"type": "card_updated", "card": "media",
             "summary": str(args.get("_summary") or "已更新音色与配乐"),
             "changed": changed, **payload}]


# ── 回退执行器 ──────────────────────────────────────────────

ROLLBACK_STATUS = {
    2: ("waiting_brief_confirm", 5),
    3: ("waiting_reference_confirm", 10),
    4: ("waiting_confirm", 15),
    5: ("waiting_storyboard_confirm", 40),
    6: ("waiting_storyboard_confirm", 40),
}


def _clear_from(project, keep_stage: int):
    """把 keep_stage 之后的产物全部清空/作废（镜像 stages._apply_copywriting 的重置逻辑）。"""
    if keep_stage <= 2:
        project.reference_candidates = []
        project.reference_assets = []
    if keep_stage <= 3:
        project.copywriting = {}
        project.script = {}
    if keep_stage <= 4:
        project.storyboard = {}
        project.segment_tasks = []
    if keep_stage <= 5:
        project.voice = {"status": "none", "version": (project.voice or {}).get("version", 0)}
        project.music = {"status": "none", "version": (project.music or {}).get("version", 0),
                         "recommendation_status": "none", "recommendation": None}
    workflow._invalidate_render(project)


def apply_rollback(project, args: dict):
    """返回 (model_result, events, terminal, fields)。"""
    target = int(args.get("stage") or args.get("to") or 0)
    if target not in ROLLBACK_STATUS:
        return {"error": "只支持回退到阶段 2-6（骨架/选图/文案/分镜/音色配乐）"}, [], None, None
    if P.active_segment_ids(project) or (project.render or {}).get("status") == "rendering":
        return {"error": "镜头正在生成或合成中，完成后才能回退"}, [], None, None
    _clear_from(project, target)
    status, progress = ROLLBACK_STATUS[target]
    project.status, project.progress = status, progress
    project.message = "已回退到之前的阶段，可重新修改"
    project.dump()
    return ({"ok": True, "to": target},
            [{"type": "rollback", "to": target}], None, None)


# ── 快速工具分发（读/查/问/改/回退） ─────────────────────────

def exec_fast(project, name: str, args: dict, step: int):
    """执行非长任务的工具。返回 (model_result, events, terminal_status, fields)。"""
    args = args or {}
    if name == "read_state":
        card = args.get("card") or args.get("kind")
        if card:
            return state.read_card(project, card), [], None, None
        return state.build_digest(project, step), [], None, None
    if name == "kb_search":
        return _kb_hits(args), [], None, None
    if name == "ask_user":
        questions = args.get("questions") or []
        return ({"acknowledged": True, "questions": questions},
                [{"type": "question", "questions": questions}], "awaiting_input", None)
    if name == "edit_plan":
        return {"ok": True}, apply_edit_plan(project, args), None, None
    if name == "edit_copywriting":
        return {"ok": True}, apply_edit_copywriting(project, args), None, None
    if name == "edit_storyboard":
        return {"ok": True}, apply_edit_storyboard(project, args), None, None
    if name == "edit_media":
        return {"ok": True}, apply_edit_media(project, args), None, None
    if name == "rollback_to":
        return apply_rollback(project, args)
    return {"error": f"未知工具: {name}"}, [], None, None


# ── 推进执行器（长任务，委托现有阶段函数，事件流透传） ────────

def _recommended_selection(project) -> dict:
    sel = {}
    for g in _group_candidates(project):
        if g["candidates"]:
            sel[str(g["shot_index"])] = g["candidates"][0]["candidate_id"]
    return sel


def _current_media_selection(project):
    voice = project.voice or {}
    music = project.music or {}
    voice_id = voice.get("voice_id") if voice.get("status") == "selected" else None
    bgm_id = (music.get("selected") or {}).get("bgm_id") if music.get("status") == "selected" else None
    explicit_none = music.get("status") == "explicit_none"
    return voice_id, None, bgm_id, explicit_none


async def run_advance(project, provider, step: int):
    """按当前阶段执行「确认并推进」，事件流直接透传（含进度与最终 done）。"""
    if step == 2:
        async for ev in run_plan_confirm(project, provider, {}):
            yield ev
    elif step == 3:
        selection = _recommended_selection(project)
        if not selection:
            yield {"type": "error", "message": "没有可确认的参考图，请先选图或重新搜图"}
            yield {"type": "done", "status": "failed"}
            return
        async for ev in run_reference_confirm(project, provider, selection):
            yield ev
    elif step == 4:
        async for ev in run_copywriting_confirm(project, provider, project.copywriting_text):
            yield ev
    elif step == 5:
        async for ev in run_storyboard_confirm(project, provider, []):
            yield ev
    elif step == 6:
        voice_id, _, bgm_id, explicit_none = _current_media_selection(project)
        async for ev in run_media_confirm(project, provider, voice_id, bgm_id, explicit_none, None):
            yield ev
    elif step == 7:
        async for ev in run_render(project, provider):
            yield ev
    else:
        yield {"type": "error", "message": "当前阶段没有可推进的动作"}
        yield {"type": "done", "status": "awaiting_input"}


# ── 给前端看的简短工具结果摘要 ────────────────────────────────

def summarize(name: str, result: dict, ok: bool) -> str:
    if not ok:
        return str((result or {}).get("error") or "工具执行失败")
    if name == "read_state":
        return f"读取 {result.get('kind', '状态摘要')}"
    if name == "kb_search":
        hits = result.get("hits") or []
        return f"命中 {len(hits)} 条" if hits else (result.get("note") or "知识库无匹配")
    if name == "ask_user":
        return f"提出 {len(result.get('questions') or [])} 个问题"
    if name == "edit_plan":
        return "内容骨架已更新"
    if name == "edit_copywriting":
        return "旁白文案已更新"
    if name == "edit_storyboard":
        return "分镜已更新"
    if name == "edit_media":
        return "音色配乐已更新"
    if name == "rollback_to":
        return f"已回退到阶段 {result.get('to')}"
    if name == "advance":
        return "推进到下一步"
    return "完成"
