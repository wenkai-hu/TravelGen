# -*- coding: utf-8 -*-
"""Agent 编排者用的项目状态摘要（digest）与按需读取。

原则：每轮只注入「精简摘要」，模型要改/看某张卡全文时用 read_state 按需取，
避免把整条会话 + 全部分镜/文案重放进上下文（那是成本失控的根源）。
"""
from __future__ import annotations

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
    return {
        "step": step,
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
        },
        "copywriting": {
            "paragraph_count": len(paragraphs),
            "first_line": _truncate(paragraphs[0].get("text") if paragraphs else "", 60),
        },
        "storyboard": {
            "shot_count": len(_flatten_shots(sb)),
            "theme": _truncate(sb.get("theme"), 60),
        },
        "media": {
            "voice": voice.get("name") if voice.get("status") == "selected" else "",
            "bgm": (music.get("selected") or {}).get("title", "") if music.get("status") == "selected" else "",
        },
        "segments": {
            "completed": sum(1 for it in seg_items if it.get("status") == "completed"),
            "failed": sum(1 for it in seg_items if it.get("status") == "failed"),
            "total": len(seg_items),
        },
        "final_ready": project.status == "completed",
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
