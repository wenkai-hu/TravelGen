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


def _state_guard(project: P.Project, allowed: set, op: str):
    if project.status not in allowed:
        _err(409, "invalid_state",
             f"{op} 需项目处于 {sorted(allowed)}，当前 {project.status}")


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

async def _run_plan_brief(project: P.Project):
    """阶段①：Director 生成内容骨架（outline + 风格卡 + 镜头需求清单），待用户确认。"""
    try:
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
        for sp in patch.shots:
            target = by_index.get(sp.shot_index)
            if target is None:
                continue
            changed = False
            for field in ("subject", "time_of_day", "shot_size"):
                new_val = getattr(sp, field)
                if new_val is not None and new_val != target.get(field):
                    target[field] = new_val
                    changed = True
            if changed:
                target["search_queries"] = []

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
        task.status, task.error = "failed", f"{type(exc).__name__}: {exc}"
        task.message = "自定义音色生成失败"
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


async def _vlm_screen(project: P.Project, provider, candidates: list[dict]) -> list[dict]:
    """对候选图做 VLM 质量筛选（quality.verdict），只保留 pass 的。"""
    semaphore = asyncio.Semaphore(6)

    async def screen_one(candidate):
        async with semaphore:
            try:
                asset = await asyncio.to_thread(
                    visual_rag.cache_candidate, project.project_id, candidate,
                    project.request.get("city", ""), project.request.get("location", ""))
                obs = await asyncio.to_thread(vlm_client.analyze_image, provider, asset["local_path"])
                quality = (obs.get("analysis") or {}).get("quality") or {}
                if quality.get("verdict") == "reject":
                    return None
                return candidate
            except Exception:
                return None  # 下载/分析失败也剔除，避免坏图进候选

    results = await asyncio.gather(*(screen_one(c) for c in candidates))
    return [c for c, kept in zip(candidates, results) if kept]


async def _run_reference_search(project: P.Project):
    """按内容骨架的镜头需求分别搜图 → VLM 质量筛选 → 不足 6 张自动补搜一轮。"""
    try:
        provider = model_client.load_image_search_config()
        vlm_provider = model_client.load_vlm_config()
        project.status, project.progress, project.message = "searching_references", 8, "正在按镜头需求搜索实景图片"
        project.dump()
        city = project.request.get("city", "")
        location = project.request.get("location", "")
        shots = (project.planning or {}).get("shot_wishlist") or []
        # 用户改过骨架的镜头，其 search_queries 被清空，这里在后台重新生成（不阻塞请求）
        for shot in shots:
            if not shot.get("search_queries"):
                shot["search_queries"] = reference_search.regenerate_shot_queries(city, location, shot)

        candidates = []
        if provider:
            if shots:
                for shot in shots:
                    batch = await asyncio.to_thread(
                        reference_search.search_shot_images, provider, city, location, shot, 6)
                    passed = await _vlm_screen(project, vlm_provider, batch) if vlm_provider else batch
                    # 不足 6 张：换一批 query 补搜一轮
                    if len(passed) < 6:
                        shot2 = dict(shot)
                        shot2["search_queries"] = reference_search.regenerate_shot_queries(city, location, shot)
                        extra = await asyncio.to_thread(
                            reference_search.search_shot_images, provider, city, location, shot2,
                            6 - len(passed))
                        passed += await _vlm_screen(project, vlm_provider, extra) if vlm_provider else extra
                    candidates.extend(passed)
            else:
                # 兜底：无 shot_wishlist（demo/异常）退回地点级搜索
                candidates = await asyncio.to_thread(
                    reference_search.search_images, provider, city, location,
                    project.request.get("theme", ""))

        unique, seen = [], set()
        for candidate in candidates:
            url = candidate.get("image_url")
            if url and url not in seen:
                seen.add(url)
                unique.append(candidate)
        project.reference_candidates = unique
        _register_user_candidates(project)
        # RAG 召回：从图片素材库按镜头需求检索最相关的历史图片，作为参考候选注入。
        # 优先语义向量（embedding + 余弦相似度），不可用时降级关键词；检索不到合适图片
        # 则不注入；素材库不可用时静默跳过，不影响千帆/手动候选。
        if P.STORAGE is not None:
            try:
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
            raise RuntimeError("没有搜索到图片候选，请检查百度千帆配置或换一个更具体的景点名称")
        project.status, project.progress = "waiting_reference_confirm", 10
        project.message = f"已按镜头需求搜图并筛选，共 {len(project.reference_candidates)} 张候选，请确认真实景点图片"
    except Exception as e:
        project.status = "failed"
        project.message = f"搜索景点图片失败｜{type(e).__name__}: {e}"
    finally:
        project.dump()


async def _run_reference_analysis(project: P.Project, selected: list[dict]):
    """缓存用户确认图片 → 逐图 VLM → PlaceVisualProfile → 启动原 Plan 流程。"""
    provider = model_client.load_vlm_config()
    try:
        if not provider:
            raise RuntimeError("VLM provider 未配置")
        project.status, project.progress, project.message = "analyzing_references", 7, "正在理解实景参考图"
        project.dump()

        semaphore = asyncio.Semaphore(3)

        async def analyze_one(candidate):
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
                    return asset, None
                except Exception as exc:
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


async def _start_project(req, user: str, project=None):
    """创建项目或把草稿启动为项目，并异步开始搜图。"""
    errs = []
    if req.scene_type not in SCENE_TYPES and req.scene_type not in SCENE_TYPE_ALIASES:
        errs.append(f"scene_type 需为 {SCENE_TYPES} 或英文别名 {list(SCENE_TYPE_ALIASES)}")
    if req.aspect_ratio not in ASPECT_RATIOS:
        errs.append(f"aspect_ratio 需为 {ASPECT_RATIOS}")
    if req.resolution not in RESOLUTIONS:
        errs.append(f"resolution 需为 {RESOLUTIONS}")
    if req.video_model not in VIDEO_MODELS:
        errs.append(f"video_model 需为 {VIDEO_MODELS}")
    if errs:
        _err(400, "invalid_param", "；".join(errs))

    request = req.model_dump()
    request["scene_type"] = SCENE_TYPE_ALIASES.get(req.scene_type, req.scene_type)  # 落库中文枚举
    pid = project.project_id if project else _new_id("p")
    project = project or P.Project(pid, request, username=user)
    project.request = request
    project.draft.pop("input", None)
    P.PROJECTS[pid] = project
    project.status, project.progress, project.message = "planning_brief", 2, "正在生成创作方案与镜头需求"
    project.dump()
    asyncio.create_task(_run_plan_brief(project))
    return {"project_id": pid, "status": "planning_brief", "progress": 2,
            "message": "正在生成创作方案与镜头需求"}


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
    if project.storyboard.get("scenes") or project.status in ("plan_confirmed", "storyboarding"):
        return f"/plan/{project.project_id}/storyboard"
    if project.copywriting or project.status in ("copywriting", "waiting_confirm") or project.interrupted_stage == "planning":
        return f"/plan/{project.project_id}"
    if project.status in ("planning_brief", "waiting_brief_confirm") or (
        (project.planning or {}).get("shot_wishlist") and not project.reference_candidates
    ):
        return f"/plan/{project.project_id}/brief"
    return f"/project/{project.project_id}/references"
