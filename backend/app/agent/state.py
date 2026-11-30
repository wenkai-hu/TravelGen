# -*- coding: utf-8 -*-
"""Agent 编排者用的项目状态摘要（digest）与按需读取。

原则：每轮只注入「精简摘要」，模型要改/看某张卡全文时用 read_state 按需取，
避免把整条会话 + 全部分镜/文案重放进上下文（那是成本失控的根源）。

另一个原则：**阶段以服务端项目状态为准**。前端传来的 step 只是「用户眼前停在哪张卡」，
改文案/改骨架会把下游分镜、镜头、成片作废，但前端 step 仍停在旧阶段；如果编排层
相信这个旧 step，就会出现「用户说再合成，advance 却回当前阶段不可推进」这种卡死。
"""
from __future__ import annotations

from ..domain import project as P
from .references import _group_candidates, _plan_payload
from .stages import (
    _copywriting_payload,
    _storyboard_payload,
    media_payload,
    public_segment_results,
)

# 卡片层级顺序：用于判断「改了上游后，哪些下游卡需要标失效」。
CARD_ORDER = {
    "params": 1,
    "plan": 2,
    "references": 3,
    "copywriting": 4,
    "storyboard": 5,
    "media": 6,
    "segments": 7,
    "finalVideo": 8,
}

# 项目状态机 status → 会话阶段 step（前端 stores/agentSession.js 的语义：
# 1=整理参数 2=内容骨架 3=参考图 4=文案 5=分镜 6=音色配乐 7=生成中 8=成片）。
# 只放「能唯一确定阶段」的状态；waiting_storyboard_confirm 这种 5/6 都可能的状态
# 交给 resolve_step 结合项目数据和前端现场判断。
STATUS_STEP = {
    "created": 1,
    "draft": 1,
    "planning_brief": 2,
    "waiting_brief_confirm": 2,
    "searching_references": 3,
    "waiting_reference_confirm": 3,
    "analyzing_references": 3,
    "planning": 4,
    "copywriting": 4,
    "waiting_confirm": 4,
    "waiting_quick_storyboard": 5,
    "plan_confirmed": 5,
    "storyboarding": 5,
    "quick_storyboarding": 5,
    "generating": 7,
    "video_ready": 7,
    "composing": 8,
    "rendering": 8,
    "completed": 8,
}

STEP_LABELS = {
    1: "整理创作参数",
    2: "内容骨架",
    3: "实景参考图",
    4: "旁白文案",
    5: "分镜表",
    6: "音色配乐",
    7: "镜头生成",
    8: "成片",
}


def _truncate(text, n: int = 80) -> str:
    text = (text or "").strip()
    if not text:
        return ""
    return text[:n] + ("…" if len(text) > n else "")


def _flatten_shots(storyboard: dict) -> list[dict]:
    shots = []
    for scene in (storyboard or {}).get("scenes", []):
        for shot in scene.get("shot_list", []):
            shots.append(shot)
    return shots


def _segment_progress(project) -> tuple[int, int]:
    """(已完成的镜头片段数, 总片段数)。没有分镜片段时返回 (0, 0)。"""
    segments = (project.storyboard or {}).get("segments") or []
    if not segments:
        return 0, 0
    results = P.merge_segment_results(project)
    completed = sum(
        1 for item in segments
        if (results.get(item.get("segment_id")) or {}).get("status") == "completed"
    )
    return completed, len(segments)


def _step_from_content(project) -> int:
    """没有可信 status 时，从项目里实际有哪些产物推断阶段（取「最早缺的那一步」）。"""
    final = project.final_video or {}
    render = project.render or {}
    if final.get("status") == "completed" and render.get("status") == "completed":
        return 8
    interrupted = str(project.interrupted_stage or "")
    if interrupted == "composing":
        return 8
    if interrupted == "generating":
        return 7
    completed, total = _segment_progress(project)
    if total:
        return 7 if completed == total else 6
    if (project.storyboard or {}).get("scenes"):
        return 5
    if (project.copywriting or {}).get("paragraphs"):
        return 4
    if project.reference_assets or project.reference_candidates:
        return 3
    if (project.planning or {}).get("shot_wishlist"):
        return 2
    return 1


def resolve_step(project, client_step=None) -> int:
    """解析当前真正处在哪个阶段（服务端权威）。

    前端 step 只在 waiting_storyboard_confirm（5 分镜 / 6 音色配乐都可能是这个状态）
    这类无法只靠数据区分的情况下，用来消解「用户眼前停在哪张卡」。
    """
    try:
        client = int(client_step) if client_step is not None else 0
    except (TypeError, ValueError):
        client = 0
    status = str(project.status or "").lower()
    if status == "failed":
        return _step_from_content(project)
    if status == "waiting_storyboard_confirm":
        # 5（审阅分镜）和 6（选音色配乐）共用这个状态：前端现场最准。
        if client in (5, 6):
            return client
        # 前端 step 已过期（例如从历史会话恢复）：按数据推断下一步。
        if (project.storyboard or {}).get("segments"):
            return 6
        voice = project.voice or {}
        music = project.music or {}
        if (voice.get("status") == "selected"
                or music.get("status") in ("selected", "explicit_none")):
            return 6
        return 5
    if status in STATUS_STEP:
        return STATUS_STEP[status]
    return _step_from_content(project)


def _blockers(project, step: int) -> list[str]:
    """当前阶段真正卡住的地方：给模型明确「下一步该调哪个工具」。"""
    status = str(project.status or "").lower()
    if status in ("planning_brief", "planning", "searching_references",
                  "analyzing_references", "copywriting", "storyboarding",
                  "quick_storyboarding", "generating", "composing", "rendering"):
        return [f"任务正在执行中（{project.message or status}），等它完成再继续操作"]
    out: list[str] = []
    if step >= 3 and not (project.reference_assets or []):
        out.append("参考图尚未确认，需要先确认/补搜参考图")
    if step >= 4 and not (project.copywriting or {}).get("paragraphs"):
        out.append("旁白文案为空，需要先生成/修改文案")
    if step >= 5 and not (project.storyboard or {}).get("scenes"):
        out.append("分镜为空（上游改动会让分镜作废），需要 rebuild_storyboard 重新拆分镜")
    if step >= 6:
        completed, total = _segment_progress(project)
        if not total:
            out.append("还没有可生成的镜头片段，需要先拆分镜")
        elif completed < total:
            out.append(f"还有 {total - completed}/{total} 个镜头片段未生成完成，需要 generate_segments")
    if step >= 8 and (project.final_video or {}).get("status") != "completed":
        out.append("还没有最终成片，需要 compose_video")
    return out


def build_digest(project, step: int) -> dict:
    """把项目状态压缩成给编排模型看的摘要。step 由前端传入（会话现场在哪张卡）。"""
    req = project.request or {}
    planning = project.planning or {}
    sb = project.storyboard or {}
    cw = project.copywriting or {}
    voice = project.voice or {}
    music = project.music or {}
    seg_items = public_segment_results(project)
    paragraphs = cw.get("paragraphs") or []
    resolved = resolve_step(project, step)
    completed, total = _segment_progress(project)
    final_ready = ((project.final_video or {}).get("status") == "completed"
                   and (project.render or {}).get("status") == "completed")
    return {
        # stage 是服务端解析出的真实阶段；client_step 仅供参考（可能已经过期）
        "stage": resolved,
        "stage_label": STEP_LABELS.get(resolved, ""),
        "client_step": step,
        "status": project.status,
        "progress": project.progress,
        "params": {k: req.get(k) for k in (
            "city", "location", "scene_type", "theme", "audience", "style",
            "duration_s", "aspect_ratio", "resolution", "mode", "language")},
        "plan": {
            "outline_count": len(planning.get("outline") or []),
            "shot_count": len(planning.get("shot_wishlist") or []),
            "style_tone": _truncate((planning.get("visual_style_bible") or {}).get("tone"), 60),
        },
        "references": {
            "candidate_count": len(project.reference_candidates or []),
            "asset_count": len(project.reference_assets or []),
            "confirmed": bool(project.reference_assets),
            # 哪些镜头一张候选图都没有：模型据此判断该补搜而不是直接确认选图
            "missing_shots": [
                g["shot_index"] for g in _group_candidates(project)
                if g["shot_index"] is not None and not g["candidates"]
            ],
        },
        "copywriting": {
            "paragraph_count": len(paragraphs),
            "first_line": _truncate(paragraphs[0].get("text") if paragraphs else "", 60),
        },
        "storyboard": {
            "shot_count": len(_flatten_shots(sb)),
            "segment_count": total,
            "theme": _truncate(sb.get("theme"), 60),
        },
        "media": {
            "voice": voice.get("name") if voice.get("status") == "selected" else "",
            "voice_ready": voice.get("status") == "selected",
            "bgm": (music.get("selected") or {}).get("title", "") if music.get("status") == "selected" else "",
            "bgm_status": music.get("status", "none"),
        },
        "segments": {
            "completed": sum(1 for it in seg_items if it.get("status") == "completed"),
            "failed": sum(1 for it in seg_items if it.get("status") == "failed"),
            "total": len(seg_items),
            "ready": bool(total) and completed == total,
        },
        "final_ready": final_ready,
        # 卡点直接告诉模型下一步该做什么，避免它靠猜/反复 read_state
        "blockers": _blockers(project, resolved),
    }


def read_card(project, kind: str | None) -> dict:
    """按需读取某张卡的完整内容（模型要改/看全文时才调用）。"""
    kind = (kind or "").strip().lower()
    if kind in ("plan", "skeleton", "brief_plan", "outline"):
        return {"kind": "plan", "data": _plan_payload(project)}
    if kind in ("references", "refs", "images"):
        groups = _group_candidates(project)
        return {"kind": "references", "data": groups}
    if kind in ("copywriting", "copy", "copywriter", "narration"):
        return {"kind": "copywriting", "data": _copywriting_payload(project)}
    if kind in ("storyboard", "sb", "shots", "分镜"):
        return {"kind": "storyboard", "data": _storyboard_payload(project)}
    if kind in ("media", "voice", "music", "音色", "配乐"):
        return {"kind": "media", "data": media_payload(project)}
    if kind in ("segments", "segment", "results", "镜头结果"):
        return {"kind": "segments", "data": public_segment_results(project)}
    if kind in ("params", "request", "brief", "参数"):
        return {"kind": "params", "data": dict(project.request or {})}
    return {"kind": "unknown", "data": {}}
