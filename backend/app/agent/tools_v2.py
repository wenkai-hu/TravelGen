# -*- coding: utf-8 -*-
"""Agent 编排者工具面 v2：跨阶段「读状态 / 改卡 / 回退 / 推进 / 重做下游」的工具与执行器。

设计原则：
- 全部包装现有确定性函数（workflow.align_brief、stages._apply_*、references.run_*），
  模型只做「决策」，执行仍走同一套状态机与作废逻辑，不与按钮路径产生两套语义。
- 改卡 = 立即应用 + 重新出卡（card_updated），并把「哪些下游被作废、下一步该做什么」
  一起返回给模型（改上游会清空下游，模型必须知道，否则会声称「都改好了」）。
- 花钱/耗时动作（检索/分析/拆分镜/生成镜头/合成）由 conductor 的授权闸门挡着；
  推进按「服务端解析出的真实阶段」执行，不按前端可能已经过期的 step。
"""
from __future__ import annotations

import asyncio

from ..domain import project as P
from ..pipeline import kb, media_catalog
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
from .tools import TOOLS, _kb_hits, _web_hits

# ── 工具 schema ──────────────────────────────────────────────
# 只新增「跨阶段」工具；阶段① 的 kb_search / ask_user 直接复用 tools.TOOLS。
SCHEMAS = {
    "read_state": {
        "type": "function",
        "function": {
            "name": "read_state",
            "description": "读取当前项目状态或某张卡的完整内容。card 取值：params / plan / references / copywriting / storyboard / media / segments；不传 card 时返回状态摘要（含服务端解析出的真实 stage、卡点 blockers）。改卡、回答「现在到哪一步/某张卡里写了什么」之前应先读，不要凭空编造。",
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
            "description": "按用户要求修改「内容骨架」卡（大纲/镜头需求/视觉风格）。只改用户要求的部分，改完自动重新输出这张卡。注意：改骨架会让下游参考图/文案/分镜/镜头/成片按影响范围作废，工具结果里会列出 invalidated。",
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
            "description": "按用户要求重写/修改「旁白文案」卡。text 是改完后的完整文案（保留【0-15s】这种时间戳段落格式）。注意：改文案会让分镜、镜头与成片作废，需要重新拆分镜（rebuild_storyboard）。",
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
            "description": "按用户要求修改「分镜表」卡的镜头（画面提示词/旁白/时长）。shots 只传要改的镜头（含 shot_id 定位）。分镜为空时不能改，要先用 rebuild_storyboard 重新拆分镜。",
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
            "description": "按用户要求选择/更换「音色与配乐」卡的音色或背景音乐。voice_id / bgm_id 必须从 read_state(media) 的结果里取（bgm_id 是 bgm_01 这种编号）；不要配乐时传 explicit_none=true。改完会作废已生成镜头/成片，需要重新生成与合成。",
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
            "description": "按用户要求回退到之前的某个阶段重新做，下游内容会作废。stage 取值：2=内容骨架 3=实景选图 4=旁白文案 5=分镜 6=音色配乐。只回退状态与清理产物，不会自动重跑；回退后用 advance 或对应工具继续。",
            "parameters": {
                "type": "object",
                "properties": {"stage": {"type": "integer", "enum": [2, 3, 4, 5, 6],
                                          "description": "要回退到的阶段"}},
                "required": ["stage"],
            },
        },
    },
    "search_references": {
        "type": "function",
        "function": {
            "name": "search_references",
            "description": (
                "重新检索实景参考图（补搜 / 换一批）。用户说「再找一下参考图」「重新搜一下」"
                "「这几张不对，换图」「某个镜头没有图」时用它。默认只补搜还没有候选图的镜头；"
                "传 shot_index 只重搜那一个镜头。只更新选图卡、不会推进到下一步；"
                "不要用 advance 或 rollback_to 代替它。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "shot_index": {"type": "integer",
                                   "description": "只重搜这个镜头序号；省略则补搜所有缺图镜头"},
                },
            },
        },
    },
    "rebuild_storyboard": {
        "type": "function",
        "function": {
            "name": "rebuild_storyboard",
            "description": (
                "按当前旁白文案重新拆分镜（重新生成「分镜表」卡）。"
                "分镜为空、或用户要求「重做分镜 / 给我看看新分镜」时用它；"
                "改过文案/骨架后分镜会被作废，重做下游前也要先用它。"
                "只重新拆分镜，不生成镜头。"
            ),
            "parameters": {"type": "object", "properties": {}},
        },
    },
    "generate_segments": {
        "type": "function",
        "function": {
            "name": "generate_segments",
            "description": (
                "按当前分镜与已选音色/配乐生成（或重新生成）全部镜头视频。"
                "花钱且耗时：只有用户明确要求「生成镜头 / 重新生成镜头」时才调用；"
                "需要先有分镜和参考音色。"
            ),
            "parameters": {"type": "object", "properties": {}},
        },
    },
    "compose_video": {
        "type": "function",
        "function": {
            "name": "compose_video",
            "description": (
                "合成 / 重新合成最终成片（拼接全部镜头并混入当前 BGM）。"
                "只有全部镜头片段都已生成完成、且用户明确要求「合成 / 重新合成成片」时才调用。"
            ),
            "parameters": {"type": "object", "properties": {}},
        },
    },
    "advance": {
        "type": "function",
        "function": {
            "name": "advance",
            "description": (
                "按项目真实阶段确认并推进，具体执行哪一步由服务端根据项目状态决定"
                "（搜图 / 分析参考图 / 重新拆分镜 / 显示音色配乐 / 生成镜头 / 合成成片），"
                "不按界面上可能已经过期的 step。只有用户明确表达「继续 / 确认 / 开始生成」"
                "等推进意图时才调用；用户只是想重新找图时用 search_references。"
            ),
            "parameters": {"type": "object", "properties": {}},
        },
    },
}


def chat_tools() -> list[dict]:
    """编排者循环用的完整工具面：阶段①的知识库/联网检索/提问 + 跨阶段的新工具。

    不包含 complete_brief（那是阶段①创建项目专用的）。
    """
    base = [t for t in TOOLS
            if t["function"]["name"] in ("kb_search", "web_search", "ask_user")]
    return base + list(SCHEMAS.values())


# ── 改卡执行器（同步：应用 + 产出 card_updated 事件） ──────────
# 返回值统一为 (model_result, events)：model_result 会回填给模型，除了 ok 还要告诉它
# 「哪些下游被作废、当前真实阶段、下一步做什么」，否则模型会以为改卡没有副作用。

def _edit_result(project, card: str, *, changed: list[str], invalidated: list[str],
                 next_hint: str, extra: dict | None = None) -> dict:
    stage = state.resolve_step(project)
    result = {
        "ok": True,
        "card": card,
        "stage": stage,
        "stage_label": state.STEP_LABELS.get(stage, ""),
        "status": project.status,
        "changed": changed,
        "invalidated": invalidated,
        "next": next_hint,
    }
    if extra:
        result.update(extra)
    return result


def _shot_signature(project) -> list[tuple]:
    return [
        (s.get("shot_index"), s.get("subject"), s.get("shot_size"), s.get("time_of_day"))
        for s in (project.planning or {}).get("shot_wishlist") or []
    ]


def apply_edit_plan(project, args: dict):
    """改内容骨架：按是否改了镜头需求，决定作废到哪一步。"""
    before = _shot_signature(project)
    patch = BriefPatch(
        outline=[{**o, "index": o.get("index", i)}
                 for i, o in enumerate(args.get("outline") or [])] or None,
        shots=list(args.get("shots") or []) or None,
        style=args.get("style") or None,
    )
    workflow.align_brief(project, patch)
    shots_changed = _shot_signature(project) != before
    # 音色/配乐与镜头需求无关：改骨架不重选媒体，保留用户已做的选择
    voice, music = project.voice, project.music
    if shots_changed:
        # 镜头变了：参考图是按镜头检索/确认的，旧的候选与确认结果都不再对应
        _clear_from(project, 2)
        project.voice, project.music = voice, music
        project.status, project.progress = ROLLBACK_STATUS[2]
        project.message = "内容骨架的镜头已修改，参考图与后续内容已作废，需要重新搜图"
        invalidated = ["references", "copywriting", "storyboard",
                       "segments", "finalVideo"]
        next_hint = ("镜头需求变了：先重新检索实景图（search_references / advance），确认参考图后"
                     "再重新生成文案、分镜、镜头并合成。")
    else:
        # 只改了大纲/风格：参考图与文案还能用，分镜及之后的镜头/成片作废
        _clear_from(project, 4)
        project.voice, project.music = voice, music
        invalidated = ["storyboard", "segments", "finalVideo"]
        if project.reference_assets:
            project.status, project.progress = ROLLBACK_STATUS[4]
            project.message = "内容骨架已修改，分镜、镜头与成片已作废，需要重新拆分镜"
            next_hint = ("参考图与旁白文案仍然有效：先重新拆分镜（rebuild_storyboard），"
                         "确认分镜后再生成镜头、合成成片。")
        else:
            # 骨架阶段（还没确认过参考图）改风格：不能直接跳到文案阶段，
            # 否则会跳过「按镜头搜实景图」这一步。
            project.status, project.progress = ROLLBACK_STATUS[2]
            project.message = "内容骨架已修改，确认骨架后会按镜头重新检索实景图"
            next_hint = ("参考图还没确认过：改完骨架后先重新检索实景图（search_references / "
                         "advance），确认参考图后再往文案、分镜、镜头、成片推进。")
    project.dump()
    payload = _plan_payload(project)
    events = [{"type": "card_updated", "card": "plan",
               "summary": str(args.get("_summary") or "已按你的要求修改内容骨架"),
               "changed": ["outline", "shots", "style"], **payload}]
    return _edit_result(project, "plan", changed=["outline", "shots", "style"],
                        invalidated=invalidated, next_hint=next_hint,
                        extra={"shots_changed": shots_changed}), events


def apply_edit_copywriting(project, args: dict):
    text = str(args.get("text") or "").strip()
    if not text:
        raise ValueError("文案不能为空")
    _apply_copywriting(project, text)
    payload = _copywriting_payload(project)
    events = [{"type": "card_updated", "card": "copywriting",
               "summary": str(args.get("_summary") or "已按你的要求修改旁白文案"),
               "changed": ["text"], **payload}]
    next_hint = ("文案已更新，分镜/镜头/成片已作废（参考图、音色、BGM 仍保留）："
                 "先重新拆分镜（rebuild_storyboard），确认分镜后生成镜头，再合成成片。")
    return _edit_result(project, "copywriting", changed=["text"],
                        invalidated=["storyboard", "segments", "finalVideo"],
                        next_hint=next_hint), events


def apply_edit_storyboard(project, args: dict):
    if not (project.storyboard or {}).get("scenes"):
        raise ValueError(
            "分镜还没生成（当前为空），不能直接改镜头。先调用 rebuild_storyboard 重新拆分镜。")
    shots_patch = list(args.get("shots") or [])
    if shots_patch:
        _apply_shot_patches(project, shots_patch)
    else:
        project.status, project.progress = "waiting_storyboard_confirm", 40
        project.message = "分镜已修改，需要重新生成镜头"
        project.dump()
    payload = _storyboard_payload(project)
    events = [{"type": "card_updated", "card": "storyboard",
               "summary": str(args.get("_summary") or "已按你的要求修改分镜"),
               "changed": ["shots"], **payload}]
    next_hint = "分镜已改：对应镜头需要重新生成（generate_segments），成片需要重新合成（compose_video）。"
    return _edit_result(project, "storyboard", changed=["shots"],
                        invalidated=["segments", "finalVideo"],
                        next_hint=next_hint), events


def apply_edit_media(project, args: dict):
    changed: list[str] = []
    voice_name = ""
    bgm_title = ""
    if args.get("voice_id"):
        voice = resolve_voice(project, args["voice_id"])
        _apply_voice(project, voice)
        changed.append("voice")
        voice_name = voice.get("name", "")
    if args.get("bgm_id") or args.get("explicit_none"):
        bgm_id = args.get("bgm_id")
        if bgm_id:
            bgm = media_catalog.find_bgm(bgm_id)
            if bgm is None:
                raise ValueError(
                    f"bgm_id「{bgm_id}」不在曲库里；先用 read_state(media) 看 bgm 列表里的 bgm_id 再选")
            if not args.get("explicit_none"):
                bgm_title = bgm.get("title", "")
        _apply_bgm(project, bgm_id, bool(args.get("explicit_none")))
        changed.append("bgm")
    if not changed:
        raise ValueError("没有给出要改的音色或配乐")
    payload = media_payload(project)
    events = [{"type": "card_updated", "card": "media",
               "summary": str(args.get("_summary") or "已更新音色与配乐"),
               "changed": changed, **payload}]
    invalidated = (["segments"] if "voice" in changed else []) + ["finalVideo"]
    has_segments = bool((project.storyboard or {}).get("segments"))
    if not has_segments:
        next_hint = ("音色配乐已保存，但当前没有镜头片段：先重新拆分镜（rebuild_storyboard）、"
                     "生成镜头（generate_segments）之后才能合成。")
    elif "voice" in changed:
        next_hint = ("换了参考音色：已生成镜头需要重新生成（generate_segments），"
                     "再重新合成成片（compose_video）。")
    else:
        next_hint = ("只换了 BGM：镜头不用重新生成，直接重新合成成片（compose_video）即可。")
    extra = {"voice": voice_name, "bgm": bgm_title,
             "bgm_status": (project.music or {}).get("status", "none")}
    return _edit_result(project, "media", changed=changed, invalidated=invalidated,
                        next_hint=next_hint, extra=extra), events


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
    stage = state.resolve_step(project)
    result = {"ok": True, "to": target, "stage": stage,
              "stage_label": state.STEP_LABELS.get(stage, ""),
              "status": project.status,
              "next": f"已回退到「{state.STEP_LABELS.get(target, target)}」：改完后用 advance / "
                      "对应工具继续往下走。"}
    return result, [{"type": "rollback", "to": target}], None, None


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
    if name == "web_search":
        result, ok = _web_hits(args)
        if not ok:
            raise RuntimeError(result.get("error") or "联网搜索不可用")
        return result, [], None, None
    if name == "ask_user":
        questions = args.get("questions") or []
        return ({"acknowledged": True, "questions": questions},
                [{"type": "question", "questions": questions}], "awaiting_input", None)
    if name == "edit_plan":
        result, events = apply_edit_plan(project, args)
        return result, events, None, None
    if name == "edit_copywriting":
        result, events = apply_edit_copywriting(project, args)
        return result, events, None, None
    if name == "edit_storyboard":
        result, events = apply_edit_storyboard(project, args)
        return result, events, None, None
    if name == "edit_media":
        result, events = apply_edit_media(project, args)
        return result, events, None, None
    if name == "rollback_to":
        return apply_rollback(project, args)
    return {"error": f"未知工具: {name}"}, [], None, None


async def exec_fast_async(project, name: str, args: dict, step: int):
    """exec_fast 的异步版本：联网检索是同步网络调用，必须丢线程池，别卡住事件循环。"""
    if name == "web_search":
        return await asyncio.to_thread(exec_fast, project, name, args, step)
    return exec_fast(project, name, args, step)


# ── 推进 / 重做下游执行器（长任务，委托现有阶段函数，事件流透传） ────────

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


def missing_reference_shots(project) -> list:
    return [g["shot_index"] for g in _group_candidates(project)
            if g["shot_index"] is not None and not g["candidates"]]


def _segment_rows(project) -> list[tuple[str, str]]:
    """[(segment_id, status)]：status 取最新任务结果，没有结果时退回分镜里的标记。"""
    segments = (project.storyboard or {}).get("segments") or []
    results = P.merge_segment_results(project)
    rows = []
    for segment in segments:
        segment_id = segment.get("segment_id")
        result = results.get(segment_id) or {}
        rows.append((segment_id, result.get("status") or segment.get("status") or "pending"))
    return rows


RECOMPOSE_HINTS = ("再合成", "重新合成", "重合成", "重新渲染", "再渲染", "重新出片",
                   "再出片", "重新生成成片", "重新做一版成片", "再来一版", "重新拼一版")
REGENERATE_HINTS = ("重新生成", "再生成", "重生成", "重新做", "重做", "再跑",
                    "重跑", "再来一遍", "重新出镜头", "重新生成镜头", "重新出")


def wants_recompose(text: str) -> bool:
    t = (text or "").strip()
    return bool(t) and any(hint in t for hint in RECOMPOSE_HINTS)


def wants_regenerate(text: str) -> bool:
    t = (text or "").strip()
    return bool(t) and any(hint in t for hint in REGENERATE_HINTS)


# ── 下游工具的前置校验：不满足时把原因回填给模型，让它先调正确的工具 ──
# 这些校验放在 conductor 调工具之前（而不是执行器内部直接报错结束本轮），
# 模型可以在同一轮里改调 rebuild_storyboard / edit_media，真正自主规划。

def rebuild_blocker(project) -> str:
    if P.active_segment_ids(project) or (project.render or {}).get("status") == "rendering":
        return "镜头正在生成/合成中，等它完成后再重做分镜"
    if not (project.copywriting_text or "").strip():
        return "还没有旁白文案，无法拆分镜；先确认/修改文案"
    return ""


def generate_blocker(project, message: str = "") -> str:
    if not (project.storyboard or {}).get("segments"):
        return ("当前没有可生成的镜头片段（分镜可能已被上游改动作废）："
                "先 rebuild_storyboard 重新拆分镜")
    busy = P.active_segment_ids(project)
    if busy:
        return f"镜头 {'、'.join(sorted(busy))} 正在生成中，等它完成后再继续"
    rows = _segment_rows(project)
    all_done = bool(rows) and all(seg_status == "completed" for _, seg_status in rows)
    if all_done and not wants_regenerate(message):
        return ("全部镜头都已生成完成，不需要重新生成；下一步是合成成片（compose_video）。"
                "如果确实要重生成，请让用户明确说「重新生成镜头」")
    voice_id, _, _, _ = _current_media_selection(project)
    if project.request.get("mode") != "quick" and not voice_id:
        return "还没有选参考音色：先用 edit_media 选一个音色，再生成镜头"
    return ""


def compose_blocker(project) -> str:
    if P.active_segment_ids(project) or (project.render or {}).get("status") == "rendering":
        return "镜头生成/成片合成正在进行中，等它完成后再试"
    rows = _segment_rows(project)
    if not rows:
        return ("还没有镜头片段（分镜可能已被上游改动作废）："
                "先 rebuild_storyboard 重新拆分镜，再 generate_segments 生成镜头")
    completed = sum(1 for _, seg_status in rows if seg_status == "completed")
    if completed < len(rows):
        return (f"还有 {len(rows) - completed}/{len(rows)} 个镜头片段没生成完成，"
                "先把镜头生成完（generate_segments）才能合成")
    return ""


async def run_rebuild_storyboard(project, provider):
    """重新拆分镜（分镜为空 / 用户要求重做分镜时）。"""
    if P.active_segment_ids(project) or (project.render or {}).get("status") == "rendering":
        # 生成/合成中：真实阶段是「生成中」，别把前端 step 拉回分镜阶段
        yield {"type": "stage", "step": state.resolve_step(project),
               "status": project.status}
        yield {"type": "error", "message": "镜头正在生成/合成中，等它完成后再重做分镜"}
        yield {"type": "done", "status": "awaiting_input"}
        return
    text = (project.copywriting_text or "").strip()
    if not text:
        yield {"type": "stage", "step": 4, "status": project.status}
        yield {"type": "error", "message": "还没有旁白文案，无法拆分镜；先确认或修改文案"}
        yield {"type": "done", "status": "awaiting_copywriting_confirm"}
        return
    yield {"type": "stage", "step": 4, "status": project.status}
    async for ev in run_copywriting_confirm(project, provider, text):
        yield ev


async def run_generate_segments(project, provider, message: str = ""):
    """按当前分镜 + 已选音色生成/重新生成全部镜头。"""
    segments = (project.storyboard or {}).get("segments") or []
    if not segments:
        yield {"type": "stage", "step": 6, "status": project.status}
        yield {"type": "error",
               "message": "当前没有可生成的镜头片段（分镜可能已被上游改动作废）："
                          "先 rebuild_storyboard 重新拆分镜"}
        yield {"type": "done", "status": "awaiting_storyboard_confirm"}
        return
    busy = P.active_segment_ids(project)
    if busy:
        yield {"type": "stage", "step": state.resolve_step(project),
               "status": project.status}
        yield {"type": "error",
               "message": f"镜头 {'、'.join(sorted(busy))} 正在生成中，等它完成后再继续"}
        yield {"type": "done", "status": "awaiting_input"}
        return
    rows = _segment_rows(project)
    all_done = bool(rows) and all(seg_status == "completed" for _, seg_status in rows)
    yield {"type": "stage", "step": 7 if all_done else 6, "status": project.status}
    if all_done and not wants_regenerate(message):
        yield {"type": "error",
               "message": "全部镜头都已生成完成，不需要重新生成；下一步是合成成片（compose_video）"}
        yield {"type": "done", "status": "video_ready"}
        return
    voice_id, _, bgm_id, explicit_none = _current_media_selection(project)
    if project.request.get("mode") != "quick" and not voice_id:
        yield {"type": "error",
               "message": "还没有选参考音色：先用 edit_media 选一个音色，再生成镜头"}
        yield {"type": "done", "status": "awaiting_media_confirm"}
        return
    async for ev in run_media_confirm(project, provider, voice_id, bgm_id, explicit_none, None):
        yield ev


async def run_compose_video(project, provider):
    """合成/重新合成最终成片（先校验镜头片段是否都已生成完成）。"""
    if P.active_segment_ids(project) or (project.render or {}).get("status") == "rendering":
        yield {"type": "stage", "step": state.resolve_step(project),
               "status": project.status}
        yield {"type": "error", "message": "镜头生成/成片合成正在进行中，等它完成后再试"}
        yield {"type": "done", "status": "awaiting_input"}
        return
    rows = _segment_rows(project)
    total = len(rows)
    completed = sum(1 for _, seg_status in rows if seg_status == "completed")
    if not total:
        yield {"type": "stage", "step": 6, "status": project.status}
        yield {"type": "error",
               "message": "还没有镜头片段（分镜可能已被上游改动作废）："
                          "先 rebuild_storyboard 重新拆分镜，再 generate_segments 生成镜头"}
        yield {"type": "done", "status": "awaiting_storyboard_confirm"}
        return
    if completed < total:
        yield {"type": "stage", "step": 7 if completed else 6, "status": project.status}
        yield {"type": "error",
               "message": f"还有 {total - completed}/{total} 个镜头片段没生成完成，"
                          "先把镜头生成完（generate_segments）才能合成"}
        yield {"type": "done", "status": "awaiting_input"}
        return
    yield {"type": "stage", "step": 8, "status": project.status}
    async for ev in run_render(project, provider):
        yield ev


async def run_advance(project, provider, step: int, message: str = ""):
    """按「服务端解析出的真实阶段」执行确认并推进，事件流直接透传（含进度与最终 done）。

    之前这里直接用前端传来的 step：改完文案后分镜/镜头/成片都被作废，但前端 step 还停在
    8，advance 只回一句「当前阶段不可推进」，agent 就卡死。现在阶段以项目状态为准。
    """
    stage = state.resolve_step(project, step)
    yield {"type": "stage", "step": stage, "status": project.status}
    if stage == 2:
        if not (project.planning or {}).get("shot_wishlist"):
            yield {"type": "error", "message": "内容骨架还没生成，无法检索实景图"}
            yield {"type": "done", "status": "awaiting_brief_confirm"}
            return
        async for ev in run_plan_confirm(project, provider, {}):
            yield ev
    elif stage == 3:
        if str(project.status) in ("searching_references", "analyzing_references"):
            yield {"type": "error", "message": "参考图正在检索/理解中，等这一步完成后再继续"}
            yield {"type": "done", "status": "awaiting_input"}
            return
        selection = _recommended_selection(project)
        if not selection:
            yield {"type": "error", "message": "还没有可确认的参考图：先重新搜图或上传自己的图"}
            yield {"type": "done", "status": "awaiting_reference_confirm"}
            return
        missing = missing_reference_shots(project)
        if missing:
            # 用户明确要求继续时不再拦，但必须说清楚这次没有覆盖到哪些镜头
            yield {"type": "narration",
                   "text": f"镜头 {'、'.join(str(index) for index in missing)} 还没有参考图，"
                           "这次先按已确认的图片继续；需要的话之后可以再让我补搜。"}
        async for ev in run_reference_confirm(project, provider, selection):
            yield ev
    elif stage == 4:
        text = (project.copywriting_text or "").strip()
        if not text:
            yield {"type": "error", "message": "还没有旁白文案，无法拆分镜；先修改或确认文案"}
            yield {"type": "done", "status": "awaiting_input"}
            return
        async for ev in run_copywriting_confirm(project, provider, text):
            yield ev
    elif stage == 5:
        if not (project.storyboard or {}).get("scenes"):
            yield {"type": "error",
                   "message": "分镜还没生成：先调用 rebuild_storyboard 重新拆分镜"}
            yield {"type": "done", "status": "awaiting_storyboard_confirm"}
            return
        async for ev in run_storyboard_confirm(project, provider, []):
            yield ev
    elif stage == 6:
        async for ev in run_generate_segments(project, provider, message):
            yield ev
    elif stage == 7:
        async for ev in run_compose_video(project, provider):
            yield ev
    elif stage == 8:
        # 已经成片后再 advance 不能默默重烧一次合成：必须用户明确说「重新合成」
        if not wants_recompose(message):
            yield {"type": "error",
                   "message": "当前已经到成片阶段。要按最新的音色/配乐重新合成，"
                              "请明确说「重新合成成片」"}
            yield {"type": "done", "status": "awaiting_input"}
            return
        async for ev in run_compose_video(project, provider):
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
    if name == "web_search":
        results = result.get("results") or []
        if not results:
            return result.get("note") or "未检索到相关结果"
        titles = "、".join((item.get("title") or "")[:18] for item in results[:3])
        return f"联网命中 {len(results)} 条：{titles}"
    if name == "ask_user":
        return f"提出 {len(result.get('questions') or [])} 个问题"
    if name == "edit_plan":
        stage = result.get("stage")
        return ("内容骨架已更新" + (f"（下游已作废，当前第 {stage} 步）" if stage else ""))
    if name == "edit_copywriting":
        return "旁白文案已更新（分镜/镜头/成片已作废）"
    if name == "edit_storyboard":
        return "分镜已更新（对应镜头需要重新生成）"
    if name == "edit_media":
        bgm = result.get("bgm") or ("无 BGM" if result.get("bgm_status") == "explicit_none" else "")
        return "音色配乐已更新" + (f"（BGM：{bgm}）" if bgm else "")
    if name == "rollback_to":
        return f"已回退到阶段 {result.get('to')}"
    if name == "search_references":
        return "已重新检索实景参考图"
    if name == "rebuild_storyboard":
        return "已重新拆分镜"
    if name == "generate_segments":
        return "镜头生成已启动"
    if name == "compose_video":
        return "成片合成已启动"
    if name == "advance":
        return "推进到下一步"
    return "完成"
