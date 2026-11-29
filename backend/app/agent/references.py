# -*- coding: utf-8 -*-
"""Agent 第二/三阶段：内容骨架 → 实景参考图 → 文案。

与第一阶段同样以事件流输出，前端在对话里渲染可编辑的「内容骨架卡」与
「按镜头分组的选图卡」，用户确认后后端复用现有 workflow 完成检索、分析与文案。
事件类型：
  phase       — 进入某个阶段（前端显示为一条过程行）
  narration   — 面向用户的解说增量（流式）
  plan        — 内容骨架（大纲 / 镜头需求 / 风格卡），前端渲染可编辑卡
  references  — 按镜头分组的候选图，前端渲染选图卡
  done        — 终止（status: awaiting_brief_confirm | awaiting_reference_confirm
                       | waiting_confirm | failed）
  error       — 出错提示
"""
from __future__ import annotations

import asyncio
import time

from ..schemas import BriefPatch
from ..services import workflow
from .stages import _copywriting_payload, _narrate

# 解说（_narrate）已统一收敛在 stages.py：带「禁止向用户索要材料」的校验与回退，
# 这里不再维护第二份实现，避免两处文案规则漂移。


def _shot_line(shot: dict) -> str:
    return "｜".join(str(shot.get(k)) for k in ("subject", "shot_size", "time_of_day")
                     if shot.get(k))


async def _run_with_heartbeat(coro, label: str, note: dict | None = None,
                              interval: float = 2.0, started_at: int | None = None):
    """跑一个长任务，期间每 interval 秒发一条 progress 事件，避免界面看起来卡死。

    progress 只带「阶段明细」（note["text"]），秒数交给前端按 started_at 本地数：
    服务端只要有一次同步调用卡住事件循环，事件间隔就会被拉长，秒数就会跳
    （曾经出现过 32 秒直接跳到 65 秒）。前端本地计时则永远是 1 秒一跳。
    """
    started_at = started_at or int(time.time() * 1000)
    task = asyncio.ensure_future(coro)
    while True:
        done, _ = await asyncio.wait({task}, timeout=interval)
        if done:
            exc = task.exception()
            if exc is not None:
                raise exc
            return
        yield {"type": "progress",
               "text": (note or {}).get("text", ""),
               "started_at": started_at}


def _group_candidates(project) -> list[dict]:
    """把候选图按镜头分组：每个镜头取带该 shot_index 的全部候选，没有则退回通用候选。

    和工作台 ReferenceSelectView 保持一致 —— 那边的分组是
    ``candidates.filter(c => c.shot_index === shot.shot_index)``，不截断。
    这里曾经限制成每镜头 4 张，导致千帆搜到的图把素材库 RAG 召回的图挤掉
    （RAG 候选追加在候选列表末尾），用户根本看不到、也就选不到。
    """
    shots = (project.planning or {}).get("shot_wishlist") or []
    candidates = project.reference_candidates or []
    generic = [c for c in candidates if c.get("shot_index") is None]
    groups = []
    for shot in shots:
        index = shot.get("shot_index")
        picked = [c for c in candidates if c.get("shot_index") == index]
        if not picked:
            picked = generic
        groups.append({
            "shot_index": index,
            "subject": shot.get("subject", ""),
            "shot_size": shot.get("shot_size", ""),
            "time_of_day": shot.get("time_of_day", ""),
            "line": _shot_line(shot),
            "candidates": [
                {"candidate_id": c.get("candidate_id"),
                 # VLM 筛选时已把图下载到本地缓存，优先用它（千帆原图有防盗链）；
                 # 素材库 RAG 召回的候选本来就是 /assets/library/images/ 本地静态路径。
                 "image_url": c.get("cached_url") or c.get("image_url"),
                 "title": c.get("title") or "实景图片",
                 "source_page_url": c.get("source_page_url", ""),
                 # 来源：qianfan_image_search=网上实景图 / rag_library=图片素材库召回
                 # / user=用户自己上传。前端据此给素材库图加角标。
                 "provider": c.get("provider", "")}
                for c in picked
            ],
        })
    return groups


def _plan_payload(project) -> dict:
    """把内容骨架整理成前端可编辑的卡（大纲 / 镜头需求 / 风格卡）。"""
    planning = project.planning or {}
    outline = [
        {
            "index": i,
            "section": o.get("section", ""),
            "title": o.get("title", ""),
            "content": o.get("content", ""),
            "duration_s": o.get("duration_s", 0),
        }
        for i, o in enumerate(planning.get("outline") or [])
    ]
    shots = [
        {
            "shot_index": s.get("shot_index"),
            "subject": s.get("subject", ""),
            "shot_size": s.get("shot_size", ""),
            "time_of_day": s.get("time_of_day", ""),
        }
        for s in (planning.get("shot_wishlist") or [])
    ]
    style = planning.get("visual_style_bible") or {}
    return {
        "outline": outline,
        "shots": shots,
        "style": {"tone": style.get("tone", ""), "people": style.get("people", "")},
        "duration_s": project.request.get("duration_s", 0),
    }


async def run_plan_agent(project, provider):
    """阶段②：生成内容骨架，交给用户在对话里查看/修改。"""
    req = project.request or {}
    # 项目刚创建时，后台协程正在生成骨架：等它跑完（只等这一份，绝不另起一份，
    # 否则两份并发的 LLM 产出会互相覆盖，用户看到的镜头数和实际搜图的镜头数就对不上）。
    await workflow.await_plan_brief(project)

    async for text in _narrate(
        provider,
        f"你刚替用户把《{req.get('theme', '宣传片')}》（{req.get('city', '')}{req.get('location', '')}，"
        f"时长 {req.get('duration_s', 0)} 秒）的内容骨架生成好了，马上就要展示给他。"
        "用一句话告诉他：骨架已经出来了，请他过一眼要不要改。",
        "内容骨架已经搭好了——大纲和每个镜头的需求都在下面，你看一下要不要改。",
    ):
        yield {"type": "narration", "text": text}

    if not (project.planning or {}).get("shot_wishlist"):
        yield {"type": "phase", "text": "生成内容骨架与镜头需求"}
        await workflow.ensure_plan_brief(project)
        if project.status == "failed":
            yield {"type": "error", "message": project.message or "生成内容骨架失败"}
            yield {"type": "done", "status": "failed"}
            return

    plan = _plan_payload(project)
    yield {"type": "plan", **plan}

    async for text in _narrate(
        provider,
        f"你已经把这 {len(plan['outline'])} 段大纲和 {len(plan['shots'])} 个镜头需求放在下面的卡片里了，"
        "材料全部在你这边，不需要用户再发任何东西。请告诉他可以直接改哪几项、确认后你就去检索实景图。"
        "用一句话说，不要罗列清单。",
        "大纲和镜头需求都在上面，段落、景别、时间都可以直接改，确认后我就按这个去找图。",
    ):
        yield {"type": "narration", "text": text}

    yield {"type": "done", "status": "awaiting_brief_confirm"}


async def run_plan_confirm(project, provider, patch: dict):
    """阶段②-确认：应用用户对骨架的修改 → 检索实景图 → 输出选图卡。"""
    outline = patch.get("outline") or []
    shots = patch.get("shots") or []
    style = patch.get("style") or None
    if outline or shots or style:
        try:
            workflow.align_brief(project, BriefPatch(
                outline=[{**o, "index": o.get("index", i)} for i, o in enumerate(outline)] or None,
                shots=[s for s in shots] or None,
                style=style or None,
            ))
            project.dump()
        except Exception as exc:  # noqa: BLE001
            yield {"type": "error", "message": f"保存骨架修改失败：{exc}"}
            yield {"type": "done", "status": "awaiting_brief_confirm"}
            return

    async for text in _narrate(
        provider,
        "用户确认了内容骨架（可能改过大纲或镜头）。接下来要按镜头检索实景图。"
        "用一句话说明你要开始搜图。",
        "好，骨架定了，我按每个镜头的需求去搜对应的实景参考图。",
    ):
        yield {"type": "narration", "text": text}

    async for event in _search_and_emit_references(project, provider):
        yield event


async def _search_and_emit_references(project, provider):
    """按镜头搜图（可复用已有候选）并输出选图卡事件。"""
    shots = (project.planning or {}).get("shot_wishlist") or []
    # 候选图已经在库里（刷新、重进、或上次搜完后又失败）时直接复用，不再花几分钟重搜；
    # 同时把状态修复回「待确认选图」。
    ready = bool(project.reference_candidates) and bool(shots)
    if ready:
        project.status, project.progress = "waiting_reference_confirm", 10
        project.message = (f"已按镜头需求搜图并筛选，共 {len(project.reference_candidates)} 张候选，"
                           "请确认真实景点图片")
        project.dump()
        yield {"type": "phase", "text": "已有候选实景图，直接进入选图", "running": False}
    else:
        project.status, project.progress = "searching_references", 8
        project.message = "正在按镜头需求搜索实景图片"
        project.dump()
        started_at = int(time.time() * 1000)
        yield {"type": "phase", "text": f"按 {len(shots)} 个镜头的需求检索实景图",
               "started_at": started_at}
        note: dict = {}
        async for ev in _run_with_heartbeat(
            workflow._run_reference_search(project, note), "实景图检索中",
            note=note, started_at=started_at,
        ):
            yield ev
        if project.status == "failed":
            yield {"type": "error", "message": project.message or "检索实景图失败"}
            yield {"type": "done", "status": "failed"}
            return

    groups = _group_candidates(project)
    total = sum(len(g["candidates"]) for g in groups)
    yield {
        "type": "references",
        "shots": groups,
        # agent 的推荐：每个镜头取第一张（搜索排序最相关），用户可自行改选
        "recommended": {str(g["shot_index"]): (g["candidates"][0]["candidate_id"]
                                              if g["candidates"] else None)
                        for g in groups},
        "total": total,
    }

    async for text in _narrate(
        provider,
        f"已经为 {len(groups)} 个镜头找到 {total} 张候选实景图，每个镜头默认选了搜索排序最靠前的一张。"
        "请用户确认或改选。用 1-2 句请用户确认。",
        "图都找好了，每个镜头我先选了一张，你可以直接确认，或点选别的图换掉。",
    ):
        yield {"type": "narration", "text": text}

    yield {"type": "done", "status": "awaiting_reference_confirm",
           "total": total, "shot_count": len(groups)}


async def run_reference_confirm(project, provider, selection: dict):
    """阶段②-确认：按用户选择缓存图片 → VLM 分析 → 生成文案。

    selection: {"镜头序号": candidate_id} 或 {"镜头序号": [candidate_id, ...]}
    """
    by_id = {c.get("candidate_id"): c for c in (project.reference_candidates or [])}
    ids, bindings = [], {}
    for shot_index, value in (selection or {}).items():
        chosen = value if isinstance(value, list) else [value]
        for candidate_id in chosen:
            if candidate_id in by_id and candidate_id not in ids:
                ids.append(candidate_id)
                bindings[candidate_id] = int(shot_index)
    if not ids:
        yield {"type": "error", "message": "没有收到有效的图片选择，请重新选一次"}
        yield {"type": "done", "status": "awaiting_reference_confirm"}
        return

    async for text in _narrate(
        provider,
        f"用户确认了 {len(ids)} 张参考图，接下来要逐张做视觉理解，再据此写旁白文案。"
        "用一句话说明你要做什么。",
        f"好，这 {len(ids)} 张我就拿去理解了，会逐张看清画面内容，再据此写旁白。",
    ):
        yield {"type": "narration", "text": text}

    started_at = int(time.time() * 1000)
    yield {"type": "phase", "text": "理解参考图画面（VLM）", "started_at": started_at}
    project.request["auto_order"] = False
    project.request["shot_bindings"] = bindings
    project.status, project.progress, project.message = (
        "analyzing_references", 10, "正在理解实景参考图")
    project.dump()

    # 复用现有协程：缓存图片 → VLM → 视觉档案 → 生成文案（内部已做异常兜底与落盘）
    note: dict = {}
    async for ev in _run_with_heartbeat(
        workflow._run_reference_analysis(project, [by_id[i] for i in ids], note),
        "画面理解与文案生成中", note=note, interval=3.0, started_at=started_at,
    ):
        yield ev

    status = project.status
    if status == "failed":
        yield {"type": "error", "message": project.message or "参考图分析失败"}
        yield {"type": "done", "status": "failed"}
        return

    if status == "waiting_confirm":
        yield {"type": "phase", "text": "根据画面写旁白文案"}
        async for text in _narrate(
            provider,
            "参考图已经分析完，旁白文案也写好了。用 1-2 句告诉用户下一步是确认文案。",
            "参考图分析完了，旁白文案也写好了，下一步我们过一下文案。",
        ):
            yield {"type": "narration", "text": text}
        cw = _copywriting_payload(project)
        yield {"type": "copywriting", **cw}
        yield {"type": "done", "status": "awaiting_copywriting_confirm",
               "assets": len(project.reference_assets or [])}
        return

    # 其它状态（如分析失败回退到待选图）
    yield {"type": "narration",
           "text": project.message or "参考图处理没有完全成功，你可以重新选一次。"}
    yield {"type": "done", "status": status}
