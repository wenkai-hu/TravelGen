# -*- coding: utf-8 -*-
"""项目流程编排：后台协程与共享的状态守卫 / 校验辅助函数。

路由层保持轻量：校验请求、调用本模块的函数或后台协程、返回结果。
这里的协程负责推进项目状态机，并在 try/finally 中落盘（重启不丢）。
"""
from __future__ import annotations

import asyncio
import copy
import logging
import os
import time
import uuid
from datetime import datetime, timedelta, timezone

from fastapi import HTTPException

from ..core.constants import (
    ASPECT_RATIOS,
    MAX_SELECTED_REFERENCES,
    RESOLUTIONS,
    SCENE_TYPE_ALIASES,
    SCENE_TYPES,
    VIDEO_MODELS,
)
from ..domain import project as P
from ..pipeline import (
    ark_client,
    composer,
    image_index,
    kb,
    media_catalog,
    model_client,
    reference_search,
    segment_planner,
    visual_rag,
    vlm_client,
    voice_sample_pipeline,
)
from ..pipeline import validate as v
from ..pipeline.demo import parse_script
from ..pipeline.pipeline import PipelineRunner, _parse_cw

runner = PipelineRunner()

log = logging.getLogger(__name__)


# ---- 辅助 ----

def _new_id(prefix: str) -> str:
    return f"{prefix}_{datetime.now():%Y%m%d_%H%M%S}_{uuid.uuid4().hex[:6]}"


def _err(status: int, code: str, message: str):
    raise HTTPException(status, detail={"code": code, "message": message, "detail": ""})


def _get_project(pid: str) -> P.Project:
    project = P.load_project(pid)
    if project is None:
        _err(404, "project_not_found", f"项目 {pid} 不存在")
    return project


def _owned_project(pid: str, username: str) -> P.Project:
    """归属校验：非本人项目一律 404（不暴露存在性）。旧数据 username 为空 → 视为垃圾，对所有人不可见。"""
    project = _get_project(pid)
    if project.username != username:
        _err(404, "project_not_found", f"项目 {pid} 不存在")
    return project


def _get_task(tid: str):
    task = P.load_any_task(tid)
    if task is None:
        _err(404, "task_not_found", f"任务 {tid} 不存在")
    return task


# 状态机内部用英文状态名，用户界面上应该说人话：409 的 message 会直接显示在对话框里
STATUS_LABELS = {
    "draft": "草稿",
    "planning": "正在生成内容骨架",
    "planning_brief": "正在生成内容骨架",
    "waiting_brief_confirm": "等待确认内容骨架",
    "searching_references": "正在检索实景图",
    "waiting_reference_confirm": "等待确认实景图",
    "analyzing_references": "正在分析参考图",
    "waiting_quick_storyboard": "等待生成分镜",
    "copywriting": "正在写旁白文案",
    "waiting_confirm": "等待确认文案",
    "storyboarding": "正在生成分镜",
    "plan_confirmed": "方案已确认",
    "waiting_storyboard_confirm": "等待确认分镜",
    "generating": "正在生成镜头",
    "video_ready": "镜头已生成",
    "composing": "正在合成成片",
    "completed": "已完成",
    "failed": "上次执行失败（可重试）",
}


def _state_guard(project: P.Project, allowed: set, op: str):
    if project.status not in allowed:
        current = STATUS_LABELS.get(project.status, project.status)
        _err(409, "invalid_state", f"当前状态「{current}」，现在还不能{op}。请先完成前面的步骤。")


def _find_shot(project: P.Project, shot_id: int) -> dict:
    for sc in project.storyboard.get("scenes", []):
        for sh in sc["shot_list"]:
            if sh["shot_id"] == shot_id:
                return sh
    _err(404, "shot_not_found", f"Shot {shot_id} 不在分镜中（可用镜头见 storyboard）")


def _require_storyboard(project: P.Project):
    if not project.storyboard.get("scenes"):
        _err(409, "invalid_state", "分镜尚未生成，请先 POST /storyboard")


def _find_segment(project: P.Project, segment_id: str) -> dict:
    segment = segment_planner.find_segment(project.storyboard, segment_id)
    if segment is None:
        _err(404, "segment_not_found", f"Segment {segment_id} 不在当前 Storyboard 中")
    return segment


def _guard_segments_available(project: P.Project, segment_ids: list[str]):
    busy = sorted(set(segment_ids) & P.active_segment_ids(project))
    if busy:
        _err(409, "segment_generating", f"Segment {busy} 正在生成，请勿重复提交")


def _invalidate_render(project: P.Project):
    """任何会改变当前画面结果的操作，都必须让旧成片退出权威状态。"""
    project.render = {"status": "none", "version": (project.render or {}).get("version", 0)}
    project.final_video = {"status": "none", "url": "", "preview_url": "", "duration_s": 0,
                           "resolution": project.request.get("resolution", "1080p"),
                           "aspect_ratio": project.request.get("aspect_ratio", "9:16")}


# ---- 后台协程（try/finally 落盘，重启不丢） ----

# 正在生成骨架的项目：同一项目只允许跑一份。
# 事故复盘：项目创建时后台已经在生成骨架，Agent 那边等超时后又自己生成了一份，
# 两份并发的 LLM 产出互相覆盖 —— 用户看到的骨架是 8 个镜头，几分钟后项目里变成 7 个
# （措辞也完全不同），于是搜图只按 7 个镜头走。单飞 + 「有骨架就不再生成」是根因修复。
BRIEF_JOBS: dict[str, asyncio.Task] = {}


def start_plan_brief(project: P.Project) -> asyncio.Task:
    """启动骨架生成任务，并保证同一项目同时只有一个在跑。"""
    existing = BRIEF_JOBS.get(project.project_id)
    if existing is not None and not existing.done():
        return existing
    task = asyncio.create_task(_run_plan_brief(project))
    BRIEF_JOBS[project.project_id] = task
    task.add_done_callback(
        lambda _task, pid=project.project_id: BRIEF_JOBS.pop(pid, None)
    )
    return task


async def await_plan_brief(project: P.Project, timeout: float = 300.0):
    """等这个项目正在跑的骨架生成结束（只等，不重复生成）。"""
    task = BRIEF_JOBS.get(project.project_id)
    if task is not None and not task.done():
        try:
            await asyncio.wait_for(asyncio.shield(task), timeout)
        except (asyncio.TimeoutError, asyncio.CancelledError):
            pass
        return
    deadline = time.monotonic() + timeout
    while project.status == "planning_brief" and time.monotonic() < deadline:
        await asyncio.sleep(1)


async def ensure_plan_brief(project: P.Project):
    """确保项目有骨架：已有就什么都不做；正在生成就等它；都没有才自己生成一份。"""
    if (project.planning or {}).get("shot_wishlist"):
        return
    task = BRIEF_JOBS.get(project.project_id)
    if task is not None and not task.done():
        await await_plan_brief(project)
        return
    # 走单飞入口再等它：并发的两个请求也只会有一份生成任务
    task = start_plan_brief(project)
    try:
        await asyncio.shield(task)
    except asyncio.CancelledError:
        pass


async def _run_plan_brief(project: P.Project):
    """阶段①：Director 生成内容骨架（outline + 风格卡 + 镜头需求清单），待用户确认。"""
    try:
        if (project.planning or {}).get("shot_wishlist"):
            # 已经确认过骨架（用户可能还改过镜头）就不要再生成：重新生成会把镜头数
            # 和内容整份换掉，后续搜图/分镜全跟着错位。要重做必须显式清空骨架。
            log.warning("项目 %s 已有骨架（%d 个镜头），跳过重复生成",
                        project.project_id, len(project.planning["shot_wishlist"]))
            return
        project.status, project.progress, project.message = "planning_brief", 3, "生成创作方案与镜头需求"
        project.dump()
        await runner.generate_brief(project)
        project.visual_assets = visual_rag.public_visual_assets(project, kb.visual_assets(project.request))
        project.status, project.progress, project.message = "waiting_brief_confirm", 5, "内容骨架待确认（可修改镜头需求与风格）"
    except Exception as e:
        project.status, project.message = "failed", f"生成创作方案失败｜{type(e).__name__}: {e}"
    finally:
        project.dump()


def _core_brief(project: P.Project) -> dict:
    """把内容骨架压缩成前端只展示的核心字段。"""
    planning = project.planning or {}
    return {
        "outline": planning.get("outline", []),
        "shots": [
            {k: s.get(k) for k in ("shot_index", "subject", "time_of_day", "shot_size")}
            for s in planning.get("shot_wishlist", [])
        ],
        "style": planning.get("visual_style_bible") or {},
    }


def align_brief(project: P.Project, patch) -> dict:
    """用户修改核心字段后，应用修改并用 LLM 对齐派生字段（search_queries 等）。"""
    planning = project.planning or {}
    outline = list(planning.get("outline", []))
    wishlist = list(planning.get("shot_wishlist", []))
    style = dict(planning.get("visual_style_bible") or {})
    # 应用大纲修改（按 index 定位）
    if patch.outline:
        for op in patch.outline:
            if 0 <= op.index < len(outline):
                if op.section:
                    outline[op.index]["section"] = op.section
                if op.title:
                    outline[op.index]["title"] = op.title
                if op.content:
                    outline[op.index]["content"] = op.content
                if op.duration_s:
                    outline[op.index]["duration_s"] = op.duration_s

    # 应用镜头修改（按 shot_index 定位）。只对「字段真正变化」的镜头清空 search_queries，
    # 交给后台搜图任务重新生成 —— 不在请求里同步调 LLM，避免超时。
    if patch.shots:
        by_index = {s.get("shot_index"): s for s in wishlist}
        added = []
        for sp in patch.shots:
            target = by_index.get(sp.shot_index)
            if target is None:
                # 卡片上有、后端没有：以「用户看到并确认的骨架」为准补上。
                # 这道兜底很关键 —— 骨架曾被并发生成覆盖时（卡片 8 个镜头、后端只剩 7 个），
                # 用户再点一次确认就能把丢掉的那个镜头找回来，而不是被静默丢掉。
                target = {
                    "shot_index": sp.shot_index,
                    "subject": sp.subject or "",
                    "shot_size": sp.shot_size or "",
                    "time_of_day": sp.time_of_day or "",
                    "search_queries": [],
                }
                wishlist.append(target)
                by_index[sp.shot_index] = target
                added.append(sp.shot_index)
                continue
            changed = False
            for field in ("subject", "time_of_day", "shot_size"):
                new_val = getattr(sp, field)
                if new_val is not None and new_val != target.get(field):
                    target[field] = new_val
                    changed = True
            if changed:
                target["search_queries"] = []
        if added:
            wishlist.sort(key=lambda s: s.get("shot_index") or 0)
            log.warning("项目 %s 的骨架补回了 %s 号镜头（卡片比后端多）",
                        project.project_id, sorted(added))

    # 应用风格卡修改
    if patch.style:
        if patch.style.tone:
            style["tone"] = patch.style.tone
        if patch.style.people:
            style["people"] = patch.style.people

    planning["outline"] = outline
    planning["shot_wishlist"] = wishlist
    planning["visual_style_bible"] = style
    project.planning = planning
    return _core_brief(project)


async def _run_plan(project: P.Project):
    try:
        if project.request.get("mode") == "quick":
            # 模式B：跳过 planning/copywriting，直接等用户调用 quick-storyboard
            project.visual_assets = visual_rag.public_visual_assets(project, kb.visual_assets(project.request))
            project.status, project.progress, project.message = "waiting_quick_storyboard", 7, "已确认参考图，请点击快速生成分镜"
        else:
            # 模式A：完整故事模式
            project.status, project.progress, project.message = "planning", 8, "生成内容大纲"
            await runner.generate_plan(project)
            project.visual_assets = visual_rag.public_visual_assets(project, kb.visual_assets(project.request))
            project.safety = {"passed": False, "checks": [
                {"type": "content", "result": "pass", "note": "知识库事实来源"},
                {"type": "copyright", "result": "review", "note": "已保留搜索来源页，发布前需人工复核"},
                {"type": "license", "result": "unknown", "note": "搜索结果不自动授予商用许可"}]}
            project.status, project.progress, project.message = "waiting_confirm", 10, "方案待确认"
    except Exception as e:
        project.status, project.message = "failed", f"生成方案失败｜{type(e).__name__}: {e}"
    finally:
        project.dump()


def _voice_failure_message(detail: str) -> str:
    """把 Seedance 原始报错翻译成用户能照做的中文；原始 detail 另存在 task.result。"""
    if voice_sample_pipeline.is_policy_error(detail):
        return ("Seedance 因内容/版权策略拒绝了这条音色样本。"
                "描述涉及未成年人、名人或影视/动漫角色声线、受版权保护的声音时容易触发；"
                "请改成成年人的原创音色描述后重新生成。")
    if "Timeout" in detail or "超时" in detail:
        return "音色样本生成超时，请稍后重新生成。"
    if "Network" in detail or "网络" in detail:
        return "查询音色任务时网络异常，请稍后重新生成。"
    return detail


async def _run_voice_task(project: P.Project, task: P.VoiceTask):
    try:
        task.progress, task.message = 5, "正在生成自定义音色试听样本"
        task.dump()
        description = task.request["description"]
        if runner.seedance is None:
            result = await asyncio.to_thread(
                voice_sample_pipeline.mock_candidate, project.project_id, task.task_id, description)
        else:
            seedance_id = (task.result or {}).get("seedance_task_id")
            if not seedance_id:
                prompt = voice_sample_pipeline.build_prompt(description)
                seedance_id, error = await asyncio.to_thread(
                    ark_client.submit_safe, runner.seedance, prompt, 5, "480p", "9:16",
                    images=None, audio=None, generate_audio=True,
                )
                if not seedance_id:
                    raise RuntimeError(error or "Seedance 自定义音色提交失败")
                task.result = {"seedance_task_id": seedance_id}
            task.progress, task.message = 15, "Seedance 正在生成音色样本"
            task.dump()
            video_url = None
            for _ in range(240):
                status, url, poll_error = await asyncio.to_thread(
                    ark_client.get_task_safe, runner.seedance, seedance_id)
                if status == "succeeded":
                    video_url = url
                    break
                if status in {"failed", "expired", "cancelled"}:
                    raise RuntimeError(poll_error or f"Seedance 音色任务 {status}")
                await asyncio.sleep(5)
            if not video_url:
                raise TimeoutError("Seedance 音色任务等待超过20分钟")
            raw_path, _ = voice_sample_pipeline.paths(project.project_id, task.task_id)
            await asyncio.to_thread(ark_client.download, video_url, str(raw_path))
            result = await asyncio.to_thread(
                voice_sample_pipeline.finalize, project.project_id, task.task_id, raw_path)
        task.result = result
        task.status, task.progress, task.message = "completed", 100, "自定义音色候选已生成，请试听确认"
    except Exception as exc:
        detail = f"{type(exc).__name__}: {exc}"
        task.status = "failed"
        task.error = _voice_failure_message(detail)
        task.message = "自定义音色生成失败"
        # 原始错误码 / 请求 id 保留在结果里供日志排查，不直接糊到界面上
        task.result = {**(task.result or {}), "error_detail": detail}
    finally:
        task.dump()


async def _run_quick_storyboard(project: P.Project):
    """模式B：直接用参考图快速生成分镜（仅画面，无旁白）"""
    try:
        await runner.generate_quick_storyboard(project)
        errors = segment_planner.validate_segment_plan(
            project.storyboard, int(project.request.get("duration_s", 0) * 1000)
        )
        if errors:
            raise ValueError("Segment 规划校验失败：" + "；".join(errors[:6]))
        # 模式B：没有旁白，voice 直接设一个默认空值（防止爆错）
        project.voice = {
            "status": "skipped",
            "version": 1,
            "reference_sha256": "",
            "reference_path": "",
        }
        project.visual_assets = visual_rag.public_visual_assets(project, kb.visual_assets(project.request))
        # quick mode 下自动设置为 explicit_none，避免后续检查失败
        music_status = (project.music or {}).get("status") or "explicit_none"
        project.music = {**(project.music or {}), "status": music_status,
                         "recommendation_status": "none", "recommendation": None,
                         "version": (project.music or {}).get("version", 0)}
        project.status, project.progress, project.message = "waiting_storyboard_confirm", 40, "分镜待确认（可修改 Shot）"
        project.dump()
    except Exception as e:
        project.status, project.message = "failed", f"快速生成分镜失败｜{type(e).__name__}: {e}"
    finally:
        project.dump()


async def _run_storyboard(project: P.Project, replan: bool = False):
    previous = (copy.deepcopy(project.storyboard), list(project.segment_tasks),
                list(project.render_tasks), copy.deepcopy(project.render),
                copy.deepcopy(project.final_video), copy.deepcopy(project.visual_assets),
                copy.deepcopy(project.music)) if replan else None
    try:
        await runner.generate_storyboard(project)
        errors = segment_planner.validate_segment_plan(
            project.storyboard, int(project.request.get("duration_s", 0)) * 1000)
        if errors:
            raise ValueError("Segment 规划校验失败：" + "；".join(errors[:6]))
        if replan:
            project.segment_tasks = []
            project.render_tasks = []
            _invalidate_render(project)
        project.visual_assets = visual_rag.public_visual_assets(project, kb.visual_assets(project.request))
        music_status = ((project.music or {}).get("status")
                        if (project.music or {}).get("status") in {"selected", "explicit_none"}
                        else "waiting_select")
        project.music = {**(project.music or {}), "status": music_status,
                         "recommendation_status": "none", "recommendation": None}
        project.status, project.progress, project.message = "waiting_storyboard_confirm", 40, "分镜待确认（可修改 Shot）"
        project.dump()
    except Exception as e:
        if previous:
            (project.storyboard, project.segment_tasks, project.render_tasks,
             project.render, project.final_video, project.visual_assets,
             project.music) = previous
            if project.final_video.get("status") == "completed":
                project.status, project.progress = "completed", 100
            elif (project.storyboard.get("segments") and
                  all(item.get("status") == "completed" for item in P.merge_segment_results(project).values()) and
                  len(P.merge_segment_results(project)) == len(project.storyboard["segments"])):
                project.status, project.progress = "video_ready", 85
            else:
                project.status, project.progress = "waiting_storyboard_confirm", 40
            project.message = f"重新规划失败，已保留原镜头｜{type(e).__name__}: {e}"
        else:
            project.status, project.message = "failed", f"分镜失败｜{type(e).__name__}: {e}"
    finally:
        project.dump()


async def _run_segment_task(project: P.Project, task: P.SegmentTask, segment_ids: list[str]):
    try:
        segments = [_find_segment(project, segment_id) for segment_id in segment_ids]
        task.init_segments(segments)
        project.status, project.progress, project.message = "generating", 45, "镜头视频生成中"
        task.dump(), project.dump()

        def sync(clips, done, total):
            task.sync_from_clips(clips)
            project.progress = 45 + int(done / total * 35)
            project.message = f"镜头视频生成中 {done}/{total} 个生成片段完成"
            task.dump(), project.dump()

        clips = await runner.generate_segments(project, segment_ids, task=task, on_progress=sync)
        sync(clips, sum(1 for clip in clips if clip["status"] == "succeeded"), len(segment_ids))
        ok = sum(1 for clip in clips if clip["status"] == "succeeded")
        task.status = "completed" if ok == len(segment_ids) else "failed"
        task.progress = 100
        task.message = f"完成 {ok}/{len(segment_ids)} 个生成片段"
        completed_ids = {
            clip["segment_id"] for clip in clips
            if clip["status"] == "succeeded" and P.voice_reference_matches(project, clip)
        }
        for segment in project.storyboard.get("segments", []):
            if segment["segment_id"] in completed_ids:
                segment["status"] = "ready"
            elif segment["segment_id"] in segment_ids and segment.get("status") == "ready":
                segment["status"] = "stale"
    except Exception as exc:
        task.status, task.error = "failed", f"{type(exc).__name__}: {exc}"
        task.message = f"视频生成失败｜{task.error}"
    finally:
        task.dump()
        P.recompute_project_status(project)
        project.dump()


async def _run_render_task(project: P.Project, task: P.RenderTask):
    try:
        project.status, project.progress, project.message = "composing", 90, "正在拼接原生音视频并生成双版本成片"
        task.progress, task.message = 15, "校验镜头与音色版本"
        task.dump(), project.dump()
        if (task.request.get("voice_version") != project.voice.get("version")
                or task.request.get("voice_reference_sha256") != project.voice.get("reference_sha256")
                or task.request.get("music_version") != project.music.get("version")):
            raise RuntimeError("合成所用的音色或 BGM 已变化，本次任务已失效")
        version = int((project.render or {}).get("version", 0)) + 1
        result = await asyncio.to_thread(
            composer.compose_project, project, P.merge_segment_results(project), version, task.task_id)
        if (task.request.get("voice_version") != project.voice.get("version")
                or task.request.get("voice_reference_sha256") != project.voice.get("reference_sha256")
                or task.request.get("music_version") != project.music.get("version")):
            raise RuntimeError("合成过程中音色或 BGM 已变化，请重新合成")
        task.result = result
        task.status, task.progress, task.message = "completed", 100, "最终视频已生成"
        project.render = {"status": "completed", "version": version, "task_id": task.task_id}
        project.final_video = result
        project.status, project.progress, project.message = "completed", 100, "最终视频已生成"
    except Exception as exc:
        task.status, task.error = "failed", f"{type(exc).__name__}: {exc}"
        task.message = "最终合成失败"
        project.render = {**(project.render or {}), "status": "failed", "error": task.error}
        project.final_video = {**(project.final_video or {}), "status": "none"}
        P.recompute_project_status(project)
        project.message = f"合成失败，可重试｜{task.error}"
    finally:
        task.dump(), project.dump()


async def _run_mix_task(project: P.Project, task: P.RenderTask):
    try:
        snapshot = task.request
        result = await asyncio.to_thread(
            composer.remix_render, copy.deepcopy(project.final_video),
            snapshot["video_gain_db"], snapshot["bgm_gain_db"], snapshot["mix_version"])
        if (project.final_video.get("version") != snapshot["render_version"]
                or project.music.get("version") != snapshot["music_version"]
                or project.render.get("status") != "completed"):
            raise RuntimeError("成片或 BGM 已变化，本次混音已失效")
        project.final_video = result
        task.result = result
        task.status, task.progress, task.message = "completed", 100, "混音已更新"
    except Exception as exc:
        task.status, task.error = "failed", f"{type(exc).__name__}: {exc}"
        task.message = "混音失败，原成片仍可使用"
    finally:
        task.dump(), project.dump()


def _register_user_candidates(project: P.Project) -> None:
    """把 project.request['assets'] 里的用户图登记成候选，并整体排在搜到的图前面。

    用户自己的照片最该被先看到；而且一图一镜、排在前面的默认更容易进选。顺序按上传先后。
    每次从 request['assets'] 整个重建，所以幂等 —— 搜图任务要跑好几秒，用户可能正好在
    这期间上传，两条路径都收敛到这里，上传端点只负责往 request['assets'] 里追加。
    函数内无 await，读改写是原子的。
    """
    city, location = project.request.get("city", ""), project.request.get("location", "")
    mine, seen = [], set()
    for asset in project.request.get("assets", []):
        url = str(asset.get("url", "")).strip()
        if not url or url in seen:
            continue
        seen.add(url)
        mine.append(visual_rag.candidate_from_user_asset(asset, city, location))
    # 搜到的候选接在后面；与用户图 URL 撞车的（理论上不该有）让给用户那一份
    project.reference_candidates = mine + [
        candidate for candidate in project.reference_candidates
        if candidate.get("provider") != "user"
        and candidate.get("image_url") not in seen
    ]


async def _vlm_screen(project: P.Project, provider, candidates: list[dict],
                      semaphore: asyncio.Semaphore | None = None) -> list[dict]:
    """对候选图做 VLM 质量筛选（quality.verdict），只保留 pass 的。

    semaphore 由调用方传入时可跨镜头共用：多个镜头同时筛选时，避免总并发翻倍把模型打满。
    """
    semaphore = semaphore or asyncio.Semaphore(6)

    async def screen_one(candidate):
        async with semaphore:
            try:
                asset = await asyncio.to_thread(
                    visual_rag.cache_candidate, project.project_id, candidate,
                    project.request.get("city", ""), project.request.get("location", ""))
            except Exception:
                return None  # 下载失败：这张图根本用不了，剔除

            # 先记下本地缓存地址，再判质量：即使 VLM 判 reject，放宽兜底仍能拿它救急。
            # （千帆原图有防盗链，前端必须用 /assets/... 的本地缓存地址才加载得出来）
            if asset.get("cached_url"):
                candidate["cached_url"] = asset["cached_url"]

            try:
                obs = await asyncio.to_thread(vlm_client.analyze_image, provider, asset["local_path"])
                quality = (obs.get("analysis") or {}).get("quality") or {}
                if quality.get("verdict") == "reject":
                    return None
            except Exception:
                return None  # VLM 不可用：无法判定质量，按原规则剔除
            return candidate

    results = await asyncio.gather(*(screen_one(c) for c in candidates))
    return [c for c, kept in zip(candidates, results) if kept]


# 按镜头并行搜图：千帆的额度按「请求次数」算，并发不等于多花钱，但别把对端打爆。
SHOT_CONCURRENCY = 3
# VLM 筛选总并发（各镜头共用）：原来是每个镜头内部 6 路、镜头之间串行，
# 现在镜头并行了，总并发仍压在 8 路以内，避免触发模型侧限流。
VLM_CONCURRENCY = 8
# 单个镜头期望筛出的候选数，不足则换一批 query 补搜。
PER_SHOT_TARGET = 6


async def _keep_downloadable(project: P.Project, candidates: list[dict],
                             limit: int = 1) -> list[dict]:
    """兜底：VLM 一张都没放行时，至少留下能下载/能显示的图。

    选图卡的「上传我的图」是为了让用户换图，不该成为「这里什么都没有」的唯一出路。
    只在前面的开方搜索都拿不到合格图时调用，因此降到「能显示即可」的标准。
    """
    kept: list[dict] = []
    city = project.request.get("city", "")
    location = project.request.get("location", "")
    for candidate in candidates:
        if len(kept) >= limit:
            break
        if not candidate.get("cached_url"):
            try:
                asset = await asyncio.to_thread(
                    visual_rag.cache_candidate, project.project_id, candidate, city, location)
            except Exception:
                continue  # 下载不下来的图前端也显示不了，跳过
            if asset.get("cached_url"):
                candidate["cached_url"] = asset["cached_url"]
        kept.append(candidate)
    return kept


async def _relaxed_fallback(project: P.Project, city: str, location: str, shot: dict,
                            image_provider: dict, vlm_provider, vlm_slot) -> list[dict]:
    """首轮 + 补搜都是 0 张时的兜底：用模型把搜索词放宽，保证至少返回 1 张。

    顺序（前一级拿不到才走下一级）：
      1) LLM 把镜头需求改写得更宽泛（去掉特写/时间/过细动作），按原门槛 VLM 筛选；
      2) 放宽后仍被 VLM 全拒 → 降到「能下载显示」标准，至少留 1 张；
      3) 千帆对放宽词仍一条搜不到 → 退回地点级搜索，再重复 1)、2)。

    为什么要放宽：镜头主体经常写得极细（如「市场商铺里封箱胶带与计算器按键的双手」），
    按原词搜实景图基本不可能命中，放宽成「市场商铺 双手 交易」才搜得到。
    """

    async def _search_and_screen(queries: list[str]) -> list[dict]:
        if not queries:
            return []
        relaxed_shot = dict(shot)
        relaxed_shot["search_queries"] = queries
        try:
            raw = await asyncio.to_thread(
                reference_search.search_shot_images, image_provider, city, location,
                relaxed_shot, PER_SHOT_TARGET)
        except Exception:
            return []
        if not raw:
            return []
        if not vlm_provider:
            return raw
        kept = await _vlm_screen(project, vlm_provider, raw, vlm_slot)
        if kept:
            return kept
        return await _keep_downloadable(project, raw, limit=1)

    relaxed_queries = await asyncio.to_thread(
        reference_search.generate_fallback_queries, city, location, shot)
    kept = await _search_and_screen(relaxed_queries)
    if kept:
        log.info("镜头 %s 首轮无图，放宽搜索词后拿到 %d 张：%s",
                 shot.get("shot_index"), len(kept), relaxed_queries)
        return kept

    # 最后一级：地点级搜索（只要这个景点在大盘上有任何实景图就能出一张）
    try:
        raw = await asyncio.to_thread(
            reference_search.search_images, image_provider, city, location,
            project.request.get("theme", ""))
    except Exception:
        return []
    if not raw:
        return []
    if not vlm_provider:
        return raw[:PER_SHOT_TARGET]
    kept = await _vlm_screen(project, vlm_provider, raw[:PER_SHOT_TARGET], vlm_slot)
    if kept:
        return kept
    return await _keep_downloadable(project, raw, limit=1)


async def _run_reference_search(project: P.Project, note: dict | None = None,
                                shot_indexes: list[int] | None = None,
                                merge: bool = False):
    """按内容骨架的镜头需求分别搜图 → VLM 质量筛选 → 不足 6 张自动补搜一轮。

    note 是给心跳用的可变字典：这里把「已处理几个镜头 / 已筛出多少张」写进去，
    由 _run_with_heartbeat 拼进 progress 事件，用户能看出任务在推进。

    shot_indexes / merge 供 agent 的「重新找图」使用（首轮搜图不传，语义不变）：
    - shot_indexes：只重搜这几个镜头，避免为了补一个镜头把整轮搜图重跑一遍；
    - merge：保留没被重搜的镜头的旧候选；被重搜的镜头如果这次一张都没搜到，
      也把旧候选留下（补搜失败不能让用户已经选好的图消失）。

    两条硬性要求（之前踩过坑）：
    1. 任何同步网络调用（LLM 生成搜索词、千帆搜图）都必须走线程池。直接在这里调
       会阻塞事件循环，心跳被拖成几十秒一跳，前端就看到秒数从 32 直接跳到 65。
    2. 镜头之间并行（有上限），否则 8 个镜头×(搜图+VLM 筛选+补搜) 串起来要好几分钟，
       表现就是「一直卡在检索实景图」。
    """
    note = note if note is not None else {}

    def say(text: str):
        note["text"] = text

    try:
        # 搜图 provider：图片搜索用千帆（豆包搜索只做文字信息搜索，不搜图）。
        image_provider = model_client.load_image_search_config()
        vlm_provider = model_client.load_vlm_config()
        project.status, project.progress, project.message = "searching_references", 8, "正在按镜头需求搜索实景图片"
        project.dump()
        city = project.request.get("city", "")
        location = project.request.get("location", "")
        all_shots = (project.planning or {}).get("shot_wishlist") or []
        shots = all_shots
        old_candidates = list(project.reference_candidates or [])
        target_indexes = {int(index) for index in (shot_indexes or [])
                          if index is not None} if shot_indexes else set()
        if target_indexes:
            shots = [
                shot for shot in all_shots
                if shot.get("shot_index") is not None
                and int(shot["shot_index"]) in target_indexes
            ]
            if not shots:
                raise RuntimeError(
                    f"没有找到要重新检索的镜头：{sorted(target_indexes)}")

        total, done, found = len(shots), 0, 0
        counter = asyncio.Lock()
        # 没拿到任何候选的镜头（搜不到 / 全被 VLM 判掉 / 搜索报错）：最后要报给用户，
        # 否则界面上只看到 N-1 组图，会以为「少搜了一个镜头」却不知道为什么。
        empty_shots: list[int] = []
        failed_shots: list[int] = []

        async def search_one_shot(shot: dict, vlm_slot: asyncio.Semaphore) -> list[dict]:
            nonlocal done, found
            batch = await asyncio.to_thread(
                reference_search.search_shot_images, image_provider, city, location, shot,
                PER_SHOT_TARGET)
            passed = (await _vlm_screen(project, vlm_provider, batch, vlm_slot)
                      if vlm_provider else batch)
            # 不足 6 张：换一批 query 补搜一轮（同样走线程池）
            if len(passed) < PER_SHOT_TARGET:
                shot2 = dict(shot)
                shot2["search_queries"] = await asyncio.to_thread(
                    reference_search.regenerate_shot_queries, city, location, shot)
                extra = await asyncio.to_thread(
                    reference_search.search_shot_images, image_provider, city, location, shot2,
                    PER_SHOT_TARGET - len(passed))
                passed += (await _vlm_screen(project, vlm_provider, extra, vlm_slot)
                           if vlm_provider else extra)
            # 仍然一张都没有：放宽搜索词再搜一轮，保证这个镜头至少出 1 张。
            # 用户明确要求不能出现「这个镜头没有检索到图片」的空卡。
            if not passed:
                passed = await _relaxed_fallback(
                    project, city, location, shot, image_provider, vlm_provider, vlm_slot)
            async with counter:
                done += 1
                found += len(passed)
                if not passed:
                    index = shot.get("shot_index")
                    if index is not None and index not in empty_shots:
                        empty_shots.append(index)
                detail = f"已处理 {done}/{total} 个镜头 · 已筛出 {found} 张"
                if empty_shots:
                    detail += f"（镜头 {sorted(empty_shots)} 暂无结果）"
                say(detail)
            return passed

        candidates: list[dict] = []
        per_shot_counts: dict[int, int] = {}
        if image_provider:
            # 用户改过骨架的镜头，其 search_queries 被清空，这里补生成（同步 LLM，必须进线程池）。
            # search_queries 只有搜图会用到；纯图库（无搜图 provider）走 embedding 查询，
            # 不需要它，所以放在 if image_provider 里，避免纯图库模式下白花一轮 LLM 调用。
            missing = [shot for shot in shots if not shot.get("search_queries")]
            if missing:
                say(f"正在生成 {len(missing)} 个镜头的搜索词")
                regenerated = await asyncio.gather(*(
                    asyncio.to_thread(reference_search.regenerate_shot_queries, city, location, shot)
                    for shot in missing))
                for shot, queries in zip(missing, regenerated):
                    shot["search_queries"] = queries
            if shots:
                shot_slot = asyncio.Semaphore(SHOT_CONCURRENCY)
                vlm_slot = asyncio.Semaphore(VLM_CONCURRENCY)

                async def guarded(shot):
                    async with shot_slot:
                        try:
                            return await search_one_shot(shot, vlm_slot)
                        except Exception as exc:  # noqa: BLE001
                            index = shot.get("shot_index")
                            if index is not None:
                                failed_shots.append(index)
                                if index not in empty_shots:
                                    empty_shots.append(index)
                            raise exc

                say(f"开始按 {total} 个镜头检索")
                results = await asyncio.gather(*(guarded(shot) for shot in shots),
                                               return_exceptions=True)
                for shot, result in zip(shots, results):
                    if isinstance(result, BaseException):
                        log.warning("镜头 %s 搜图失败（已跳过该镜头）：%s",
                                    shot.get("shot_index"), result)
                    else:
                        candidates.extend(result)
                        index = shot.get("shot_index")
                        if index is not None:
                            per_shot_counts[int(index)] = len(result)
                # 全挂才整体失败；个别镜头失败不影响其它镜头出图
                if not candidates:
                    first_error = next((r for r in results if isinstance(r, BaseException)), None)
                    if first_error is not None:
                        raise first_error
            else:
                # 兜底：无 shot_wishlist（demo/异常）退回地点级搜索
                say("按地点检索实景图")
                candidates = await asyncio.to_thread(
                    reference_search.search_images, image_provider, city, location,
                    project.request.get("theme", ""))

        unique, seen = [], set()
        for candidate in candidates:
            url = candidate.get("image_url")
            if url and url not in seen:
                seen.add(url)
                unique.append(candidate)
        if merge and target_indexes:
            # 只重搜部分镜头：其它镜头的候选原样保留；被重搜的镜头这次没搜到图时，
            # 也保留它原来的候选（补搜失败不能把用户已经选好的图弄丢）。
            def _still_useful(candidate: dict) -> bool:
                index = candidate.get("shot_index")
                if index is None:
                    return True  # 用户上传的通用候选：任何镜头都能用
                try:
                    index = int(index)
                except (TypeError, ValueError):
                    return True
                if index not in target_indexes:
                    return True
                return per_shot_counts.get(index, 0) == 0

            preserved = [c for c in old_candidates if _still_useful(c)]
            project.reference_candidates = unique + preserved
        else:
            project.reference_candidates = unique
        _register_user_candidates(project)
        # RAG 召回：从图片素材库按镜头需求检索最相关的历史图片，作为参考候选注入。
        # 优先语义向量（embedding + 余弦相似度），不可用时降级关键词；检索不到合适图片
        # 则不注入；素材库不可用时静默跳过，不影响千帆/手动候选。
        if P.STORAGE is not None:
            try:
                say("正在从素材库召回相似实景图")
                library_images = await asyncio.to_thread(
                    P.STORAGE.images_for_retrieval, project.username)
                existing_urls = {c.get("image_url") for c in project.reference_candidates}
                # 查询规范化 + embedding 都是同步网络请求，放进线程池，避免阻塞事件循环
                recommended = await asyncio.to_thread(
                    image_index.recommend_images,
                    library_images, city, location, shots,
                    exclude_urls=existing_urls)
                project.reference_candidates.extend(recommended)
            except Exception:
                pass
        if not project.reference_candidates:
            raise RuntimeError("没有找到可用图片候选：图库中暂无该景点的实景图，可上传自己的照片或换一个更具体的景点名称")
        project.status, project.progress = "waiting_reference_confirm", 10
        if merge:
            project.message = (f"已重新检索实景图，共 {len(project.reference_candidates)} 张候选，"
                               "请继续选图或确认")
        else:
            project.message = f"已按镜头需求搜图并筛选，共 {len(project.reference_candidates)} 张候选，请确认真实景点图片"
        # 个别镜头没结果要明说（千帆 / 图库 RAG 两种来源统一兜底）：
        # 该镜头没有「镜头专属候选」、且库里也没有「通用候选（用户上传）」才算空。
        # 之前只在千帆分支里统计 empty_shots，禁掉千帆只剩图库时这里永远不触发，
        # 用户只看到 N-1 组图却不知道为什么。
        generic_available = any(c.get("shot_index") is None for c in project.reference_candidates)
        missing = sorted({
            s.get("shot_index") for s in all_shots
            if s.get("shot_index") is not None
            and not any(c.get("shot_index") == s.get("shot_index")
                        for c in project.reference_candidates)
            and not generic_available
        })
        if missing:
            summary = (f"镜头 {'、'.join(str(i) for i in missing)} 没有检索到可用图片，"
                       "可以在选图卡里单独补搜或上传自己的照片")
            project.message = f"{project.message}（{summary}）"
            note["text"] = summary
            log.warning("项目 %s 有 %d 个镜头没拿到候选：%s",
                        project.project_id, len(missing), missing)
    except Exception as e:
        project.status = "failed"
        project.message = f"搜索景点图片失败｜{type(e).__name__}: {e}"
    finally:
        project.dump()


async def _run_reference_analysis(project: P.Project, selected: list[dict],
                                  note: dict | None = None):
    """缓存用户确认图片 → 逐图 VLM → PlaceVisualProfile → 启动原 Plan 流程。"""
    note = note if note is not None else {}
    provider = model_client.load_vlm_config()
    try:
        if not provider:
            raise RuntimeError("VLM provider 未配置")
        project.status, project.progress, project.message = "analyzing_references", 7, "正在理解实景参考图"
        project.dump()

        semaphore = asyncio.Semaphore(3)
        analyze_done = 0
        analyze_lock = asyncio.Lock()

        async def analyze_one(candidate):
            nonlocal analyze_done
            async with semaphore:
                try:
                    asset = await asyncio.to_thread(
                        visual_rag.cache_candidate,
                        project.project_id,
                        candidate,
                        project.request.get("city", ""),
                        project.request.get("location", ""),
                    )
                    asset["observation"] = await asyncio.to_thread(
                        vlm_client.analyze_image, provider, asset["local_path"])
                    asset["analysis_status"] = "completed"
                    async with analyze_lock:
                        analyze_done += 1
                        note["text"] = f"已理解 {analyze_done}/{len(selected)} 张参考图"
                    return asset, None
                except Exception as exc:
                    async with analyze_lock:
                        analyze_done += 1
                        note["text"] = f"已理解 {analyze_done}/{len(selected)} 张参考图"
                    return None, f"{type(exc).__name__}: {exc}"

        results = await asyncio.gather(*(analyze_one(candidate) for candidate in selected))
        assets, failures = [], []
        seen_assets = set()
        for candidate, (asset, error) in zip(selected, results):
            if asset and asset["asset_id"] not in seen_assets:
                seen_assets.add(asset["asset_id"])
                assets.append(asset)
            else:
                failures.append({"candidate_id": candidate.get("candidate_id"), "error": error})
        if not assets:
            # 逐图原因必须带出来，否则只剩一句"都失败了"，无从排查
            detail = "；".join(
                f"{f['candidate_id']}: {f['error']}" for f in failures[:3])
            raise RuntimeError(f"所有参考图均下载或分析失败（{detail}）")

        project.reference_assets = assets
        project.reference_version += 1
        project.visual_profile = visual_rag.build_visual_profile(
            project.request.get("city", ""), project.request.get("location", ""), assets)
        project.visual_profile["analysis_failures"] = failures
        project.visual_assets = visual_rag.public_visual_assets(project, kb.visual_assets(project.request))
        project.message = f"完成 {len(assets)}/{len(selected)} 张参考图分析，开始生成方案"
        project.dump()
        # 第三档：用户从千帆搜索结果里选中并确认的图，自动归档进图片素材库（复用已跑好的 VLM 分析打标）。
        await asyncio.to_thread(_archive_reference_images, project, assets)
    except Exception as e:
        project.status, project.progress = "waiting_reference_confirm", 5
        project.message = f"参考图分析失败，请重新选择｜{type(e).__name__}: {e}"
        project.dump()
        return

    if project.request.get("mode") == "quick":
        project.status, project.progress, project.message = "waiting_quick_storyboard", 12, "已确认参考图，请点击快速生成分镜"
        project.dump()
    else:
        await _run_copywriting(project)


def _archive_reference_images(project: P.Project, assets: list[dict]) -> None:
    """第三档：把用户从千帆搜索确认的实景参考图归档进图片素材库。

    只归档「外部搜索来的图」：
    - provider=rag_library / 路径在 /assets/library/ 下的，本来就是从素材库选出来的，
      再归档会造出一份内容相同的个人副本；
    - 内容哈希已在库里（系统图库/机构图库已有同一张图）时同样跳过。
    复用参考图阶段已跑好的 VLM 观察结果打标签，避免二次调用；归档失败不影响项目推进。
    """
    if P.STORAGE is None:
        return
    for asset in assets:
        local = asset.get("local_path")
        if not local or not os.path.isfile(local):
            continue
        # 素材库内部图片不再回灌成 qianfan
        if str(asset.get("provider") or "") == "rag_library":
            continue
        if str(asset.get("original_url") or "").startswith("/assets/library/"):
            continue
        try:
            with open(local, "rb") as f:
                data = f.read(visual_rag.MAX_IMAGE_BYTES + 1)
            stored = image_index.store_image(data)
            sha = asset.get("sha256") or stored["sha256"]
            # 同一张图已在库中（尤其系统/机构共享图）就不再建个人副本
            if P.STORAGE.find_image_by_sha(project.username, sha):
                continue
            analysis = ((asset.get("observation") or {}).get("analysis")) or {}
            name = (asset.get("title") or asset.get("place_name") or "千帆选图").strip() or "千帆选图"
            tags = image_index.tags_from_reference_analysis(analysis)
            description = str(analysis.get("summary", "")).strip()
            record = P.STORAGE.add_image(
                project.username, source="qianfan", name=name,
                storage_key=stored["storage_key"],
                metadata={
                    "sha256": sha,
                    "width": asset.get("width"), "height": asset.get("height"),
                    "place_name": asset.get("place_name"), "city": asset.get("city"),
                    "provider": asset.get("provider", "qianfan_image_search"),
                    "source_page_url": asset.get("source_page_url", ""),
                    "analysis_status": "completed",
                },
                tags=tags,
                description=description)
            # 同步补向量：文本向量 + 画面向量，归档后即可被下一次创作的 RAG 召回命中
            try:
                vector = image_index.embed_image(record)
                P.STORAGE.set_image_vector(project.username, record["id"], vector)
            except Exception as exc:
                log.warning("千帆归档补文本向量失败 %s: %s", record["id"], exc)
            try:
                visual = image_index.embed_visual(str(local))
                P.STORAGE.set_image_visual_vector(project.username, record["id"], visual)
            except Exception as exc:
                log.warning("千帆归档补画面向量失败 %s: %s", record["id"], exc)
        except Exception as exc:
            # 归档失败（文件丢失/入库异常）绝不影响项目继续推进，但要留痕便于排查
            log.warning("千帆选图归档失败 %s: %s", local, exc)
            continue


async def _run_copywriting(project: P.Project):
    """选图之后：基于已确认的视觉档案生成文案（story 模式）。"""
    try:
        project.status, project.progress, project.message = "copywriting", 12, "生成宣传文案"
        project.dump()
        await runner.generate_copywriting(project)
        project.visual_assets = visual_rag.public_visual_assets(project, kb.visual_assets(project.request))
        project.safety = {"passed": False, "checks": [
            {"type": "content", "result": "pass", "note": "知识库事实来源"},
            {"type": "copyright", "result": "review", "note": "已保留搜索来源页，发布前需人工复核"},
            {"type": "license", "result": "unknown", "note": "搜索结果不自动授予商用许可"}]}
        project.status, project.progress, project.message = "waiting_confirm", 15, "方案待确认"
    except Exception as e:
        project.status, project.message = "failed", f"生成文案失败｜{type(e).__name__}: {e}"
    finally:
        project.dump()


_VIDEO_MODEL_LABELS = {
    "seedance-2.5": "Seedance 2.5",
    "seedance-2.0": "Seedance 2.0-fast",
    "h3": "MiniMax H3",
}


def _align_video_resolution(video_model: str, resolution: str) -> tuple[str, str]:
    """把请求分辨率收敛到该视频模型实际能做到的档位。

    界面统一提供 720p / 1080p 两档；2.5 两档都行，2.0-fast 与自建 MiniMax H3
    最高只到 720p。这里不拦建项目，直接收敛到上限并给出提示文案，避免用户
    「选了某个模型就选不到 1080p」的困惑，也不会出现建了项目才逐镜头 400。

    返回 (实际分辨率, 提示文案)；无需调整时文案为空串。
    """
    from ..pipeline import ark_client, model_client

    provider = model_client.load_video_config(video_model)
    if resolution in ark_client.supported_resolutions(provider):
        return resolution, ""
    effective, _ = ark_client.clamp_resolution(provider, resolution)
    label = _VIDEO_MODEL_LABELS.get(video_model, video_model)
    return effective, f"（{label} 最高支持 {effective}，已自动调整）"


async def _start_project(req, user: str, project=None):
    """创建项目或把草稿启动为项目，并异步开始搜图。"""
    errs = []
    if req.scene_type not in SCENE_TYPES and req.scene_type not in SCENE_TYPE_ALIASES:
        errs.append(f"scene_type 需为 {SCENE_TYPES} 或英文别名 {list(SCENE_TYPE_ALIASES)}")
    if req.aspect_ratio not in ASPECT_RATIOS:
        errs.append(f"aspect_ratio 需为 {ASPECT_RATIOS}")
    if req.video_model not in VIDEO_MODELS:
        errs.append(f"video_model 需为 {VIDEO_MODELS}")
    if errs:
        _err(400, "invalid_param", "；".join(errs))

    # 分辨率按所选视频模型收敛（2.0-fast / H3 最高 720p），不拦截建项目
    aligned_resolution, resolution_note = _align_video_resolution(
        req.video_model, req.resolution)

    request = req.model_dump() # pydantic->python dict
    request["resolution"] = aligned_resolution
    request["scene_type"] = SCENE_TYPE_ALIASES.get(req.scene_type, req.scene_type)  # 落库中文枚举
    pid = project.project_id if project else _new_id("p")
    project = project or P.Project(pid, request, username=user)
    project.request = request
    project.draft.pop("input", None)
    P.PROJECTS[pid] = project
    project.status, project.progress = "planning_brief", 2
    project.message = f"正在生成创作方案与镜头需求{resolution_note}"
    project.dump()
    # 走单飞入口：后面 /agent/plan 只会等这一份，不会另起一份覆盖它
    start_plan_brief(project)
    return {"project_id": pid, "status": "planning_brief", "progress": 2,
            "message": project.message}


def retry_job(project: P.Project):
    """失败项目重试时该跑哪个协程 → (目标状态, 协程 | None)。

    重点：骨架（shot_wishlist）已经有了就绝不再重新生成。
    真实事故：项目在搜图阶段因千帆 429 失败（有骨架、没有候选），重试走进了
    「重新生成骨架」分支，把用户已经确认的 8 个镜头整份换成新生成的 7 个，
    之后的搜图自然只按 7 个镜头走，和对话里那张 8 镜头的骨架卡对不上。
    """
    has_brief = bool((project.planning or {}).get("shot_wishlist"))
    stage = project.interrupted_stage
    if stage == "storyboarding" or (
        project.copywriting and not project.storyboard.get("scenes")
    ):
        return "storyboarding", _run_storyboard(project)
    if stage in ("planning", "copywriting") or project.reference_assets:
        if project.request.get("mode") == "quick":
            return "waiting_quick_storyboard", None
        return "copywriting", _run_copywriting(project)
    if not has_brief:
        # 骨架没生成出来（或生成被打断）：从头生成骨架
        return "planning_brief", _run_plan_brief(project)
    # 骨架已在：只重跑搜图，不动骨架
    return "searching_references", _run_reference_search(project)


async def _run_bgm_recommendations(project: P.Project, plan_version: int,
                                   storyboard_version: int | None):
    try:
        recommendation = await asyncio.to_thread(media_catalog.recommend_bgm, project, runner.kimi)
        if (project.plan_version != plan_version
                or project.storyboard.get("storyboard_version") != storyboard_version):
            return
        selection_status = ((project.music or {}).get("status")
                            if (project.music or {}).get("status") in {"selected", "explicit_none"}
                            else "waiting_select")
        project.music = {**(project.music or {}), "status": selection_status,
                         "recommendation_status": "ready", "recommendation": recommendation,
                         "warning": None}
    except Exception as exc:
        if (project.plan_version != plan_version
                or project.storyboard.get("storyboard_version") != storyboard_version):
            return
        selection_status = ((project.music or {}).get("status")
                            if (project.music or {}).get("status") in {"selected", "explicit_none"}
                            else "waiting_select")
        project.music = {**(project.music or {}), "status": selection_status,
                         "recommendation_status": "failed", "recommendation": None,
                         "warning": f"KIMI 选曲建议不可用：{exc}"}
    finally:
        project.dump()


def project_resume_url(project):
    if project.status == "draft":
        return f"/?draft={project.project_id}"
    # 主动回退到文案这一步时，旧分镜还在库里（重新确认方案时才作废），
    # 但续做入口必须是方案页，不能被 storyboard.scenes 抢先判成「去分镜页」。
    if project.status == "waiting_confirm":
        return f"/plan/{project.project_id}"
    if project.storyboard.get("scenes") or project.status in ("plan_confirmed", "storyboarding"):
        return f"/plan/{project.project_id}/storyboard"
    if project.copywriting or project.status in ("copywriting",) or project.interrupted_stage == "planning":
        return f"/plan/{project.project_id}"
    if project.status in ("planning_brief", "waiting_brief_confirm") or (
        (project.planning or {}).get("shot_wishlist") and not project.reference_candidates
    ):
        return f"/plan/{project.project_id}/brief"
    return f"/project/{project.project_id}/references"
