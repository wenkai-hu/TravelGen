# -*- coding: utf-8 -*-
"""Agent 第三阶段及之后：文案 → 分镜 → 音色/BGM → 逐镜头生成 → 合成成片。

与 references.py 同风格：产出事件流，前端按事件类型渲染可编辑卡片；
后端复用现有 workflow 后台协程，不重复实现生成逻辑。
事件类型：
  copywriting  — 旁白文案（text / titles），前端渲成可编辑卡
  storyboard   — 分镜（theme + shots[]），前端渲成可编辑卡
  media        — 音色预设 + BGM 曲库（voices / bgm / current），前端渲成选择卡
  final        — 成片（video），前端渲成播放卡
  复用 phase / narration / progress / done / error
"""
from __future__ import annotations

import asyncio
import time

from ..domain import project as P
from ..pipeline import media_catalog, model_client, segment_planner
from ..pipeline.demo import parse_script
from ..pipeline.pipeline import _parse_cw
from ..pipeline.validate import clean_copywriting_text, clean_hashtags, clean_titles
from ..services import workflow

NARRATOR_SYSTEM = (
    "你是文旅短视频创作助手，正在向用户汇报进度。"
    "用一句不超过 40 字的话，第一人称说明你刚刚完成的事，并提示用户接下来确认哪里。"
    "材料都已经在界面上生成好了，直接请用户查看即可。"
)

# 解说只负责「交代刚完成的事」。模型偶发把自己当成提问方（"我这边还没收到那 4 段大纲"），
# 这类输出和下方卡片直接矛盾，用户会以为流程坏了。宁可朴素也不要自相矛盾：
# 一旦命中这些特征，直接回退到固定话术。
_NARRATION_BAD_PHRASES = (
    "还没收到", "没收到", "等我收到", "麻烦先发", "请先发", "先发我看", "发我看",
    "麻烦提供", "请提供", "请补充", "还没给", "麻烦给",
)
_NARRATION_MAX_CHARS = 80


def narration_ok(text: str) -> bool:
    """解说是否可信：非空、够短（一两句）、没有向用户索要材料。"""
    text = (text or "").strip()
    if not text or len(text) > _NARRATION_MAX_CHARS:
        return False
    return not any(phrase in text for phrase in _NARRATION_BAD_PHRASES)


async def _narrate(provider, prompt: str, fallback: str):
    """生成一小段解说；模型输出不可靠时回退到固定话术。

    先缓冲再一次性发出：这些解说只有一两句，缓冲不会明显拖慢，但能保证不会把
    一段和下方卡片矛盾的半截话推给用户（流式发出去就收不回来了）。
    """
    if provider is None:
        yield fallback
        return
    chunks: list[str] = []
    try:
        async for kind, text in model_client.call_model_stream(
            provider,
            [{"role": "system", "content": NARRATOR_SYSTEM},
             {"role": "user", "content": prompt}],
        ):
            if kind == "content" and text:
                chunks.append(text)
    except Exception:  # noqa: BLE001
        chunks = []
    text = "".join(chunks).strip()
    yield text if narration_ok(text) else fallback


async def _run_with_heartbeat(coro, label: str, note: dict | None = None,
                              interval: float = 2.0, started_at: int | None = None):
    """跑一个长任务，期间每 interval 秒发一条 progress 事件，避免界面看起来卡死。

    秒数不在服务端算：事件间隔会被同步调用拖长（曾把 32 秒拖成 65 秒），
    这里只发 started_at，前端按它本地每秒累加，保证是一条平滑的计时。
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


def _copywriting_payload(project) -> dict:
    cw = project.copywriting or {}
    return {
        # text 由 copywriting_text 现算并顺带清洗（历史脏数据自愈）
        "text": project.copywriting_text,
        "titles": clean_titles(cw.get("titles") or []),
        "paragraphs": cw.get("paragraphs") or [],
    }


def _storyboard_payload(project) -> dict:
    shots = []
    for scene in project.storyboard.get("scenes", []):
        for shot in scene.get("shot_list", []):
            shots.append({
                "shot_id": shot.get("shot_id"),
                "duration_s": shot.get("duration_s", 0),
                "narration": shot.get("narration", ""),
                "prompt": shot.get("prompt", ""),
                "shot_size": shot.get("shot_size", ""),
                "subject": shot.get("subject", ""),
                "camera": shot.get("camera", {}),
            })
    return {
        "theme": project.storyboard.get("theme", ""),
        "shots": shots,
    }


def _public_voice(voice: dict | None) -> dict | None:
    """音色对象去掉本机路径，只留浏览器能用的展示/试听字段。"""
    if not voice:
        return None
    return {k: v for k, v in voice.items()
            if k not in {"reference_path", "local_path", "raw_video_path"}}


def public_voice_candidates(project) -> list[dict]:
    """本项目已提交的自定义音色候选（含生成中的），供选择卡展示与轮询。"""
    items = []
    for task_id in project.voice_tasks:
        task = P.load_voice_task(task_id)
        if task is None:
            continue
        request = task.request or {}
        result = {k: v for k, v in (task.result or {}).items()
                  if k not in {"reference_path", "local_path", "raw_video_path",
                               "seedance_task_id"}}
        items.append({
            "task_id": task.task_id,
            "status": task.status,
            "progress": task.progress,
            "message": task.message,
            "error": task.error,
            "description": request.get("description", ""),
            "name": request.get("name") or result.get("name", ""),
            "result": result,
            "created_at": task.created_at,
        })
    return items


def library_voices(project) -> list[dict]:
    """用户已保存的音色（含项目里生成过的候选）：可直接试听并选用。"""
    if P.STORAGE is None:
        return []
    try:
        return P.STORAGE.voices(project.username)
    except Exception:  # noqa: BLE001 —— 素材库是增强能力，读不到不能挡住选择卡
        return []


def public_segment_results(project) -> list[dict]:
    """逐镜头生成结果（含失败原因与成片地址），供 agent 生成结果卡展示 / 重试定位。"""
    results = P.merge_segment_results(project)
    shots = {
        shot.get("shot_id"): shot
        for scene in project.storyboard.get("scenes", [])
        for shot in scene.get("shot_list", [])
    }
    items = []
    for segment in project.storyboard.get("segments", []):
        segment_id = segment.get("segment_id")
        result = results.get(segment_id) or {}
        shot_ids = list(segment.get("shot_ids") or [])
        items.append({
            "segment_id": segment_id,
            "shot_ids": shot_ids,
            "status": result.get("status") or segment.get("status") or "pending",
            "error": result.get("error") or "",
            "video_url": result.get("video_url") or "",
            "duration_ms": segment.get("duration_ms", 0),
            # 文本策略拒绝时要让用户看到是哪句描述触发的
            "narration": " ".join(str(shots[sid].get("narration") or "")
                                  for sid in shot_ids if sid in shots).strip(),
            "prompt": " ".join(str(shots[sid].get("prompt") or "")
                               for sid in shot_ids if sid in shots).strip(),
        })
    return items


def media_payload(project) -> dict:
    voices = [
        {k: v for k, v in item.items() if k != "local_path"}
        for item in media_catalog.voice_presets()
    ]
    bgm = [
        {k: v for k, v in item.items() if k != "local_path"}
        for item in media_catalog.bgm_catalog()
    ]
    voice = project.voice or {}
    music = project.music or {}
    selected = voice.get("status") == "selected"
    recommendation = music.get("recommendation") or None
    if isinstance(recommendation, dict):
        # 建议里可能有本机路径等内部字段，只透出前端展示需要的纯文本字段
        recommendation = {k: v for k, v in recommendation.items()
                          if k in {"style", "tempo", "instruments", "mood", "reason",
                                   "search_keywords", "example_tracks"}}
    return {
        "voices": voices,
        "bgm": bgm,
        # 用户自己的音色库 + 本项目的自定义候选：agent 卡里可直接试听/选用
        "library_voices": library_voices(project),
        "voice_candidates": public_voice_candidates(project),
        "current_voice_id": voice.get("voice_id", "") if selected else "",
        "current_voice": _public_voice(voice) if selected else None,
        "current_music_status": music.get("status", "none"),
        "current_bgm_id": (music.get("selected") or {}).get("bgm_id", ""),
        # AI 选曲建议：工作台有「AI 选曲方向」，agent 卡同样透出
        "music_recommendation_status": music.get("recommendation_status", "none"),
        "music_recommendation": recommendation,
        "music_recommendation_warning": music.get("warning") or "",
    }


# ── 阶段③：文案 ──

async def run_copywriting_agent(project, provider):
    """读取已有文案（参考图分析时已生成），交给用户查看/修改。"""
    cw = _copywriting_payload(project)
    async for text in _narrate(
        provider,
        f"参考图已经分析完，旁白文案也写好了，共 {len(cw['paragraphs'])} 段。"
        "请用户确认或修改文案。用 1-2 句说明可以改正文。",
        "旁白文案写好了，正文可以直接改，确认后我就按它拆分镜。",
    ):
        yield {"type": "narration", "text": text}
    yield {"type": "copywriting", **cw}
    yield {"type": "done", "status": "awaiting_copywriting_confirm"}


async def run_copywriting_confirm(project, provider, text: str):
    """应用文案修改 → 生成分镜 → 输出分镜卡。"""
    _apply_copywriting(project, text)

    async for text_ in _narrate(
        provider,
        "文案已确认。接下来把它拆成分镜表。用一句话说明你要拆分镜。",
        "文案定了，我来把它拆成分镜表，一个镜头一个画面。",
    ):
        yield {"type": "narration", "text": text_}

    started_at = int(time.time() * 1000)
    yield {"type": "phase", "text": "把文案拆分为分镜", "started_at": started_at}
    async for ev in _run_with_heartbeat(workflow._run_storyboard(project), "分镜生成中",
                                       started_at=started_at):
        yield ev
    if project.status == "failed":
        yield {"type": "error", "message": project.message or "分镜生成失败"}
        yield {"type": "done", "status": "failed"}
        return

    sb = _storyboard_payload(project)
    yield {"type": "storyboard", **sb}
    async for text_ in _narrate(
        provider,
        f"分镜表拆好了，共 {len(sb['shots'])} 个镜头。请用户检查每个镜头的画面与旁白，"
        "确认后下一步选音色和配乐。用 1-2 句说明可以改镜头。",
        f"分镜出来了，一共 {len(sb['shots'])} 个镜头，画面描述和旁白都能改，确认后我们选音色和配乐。",
    ):
        yield {"type": "narration", "text": text_}
    yield {"type": "done", "status": "awaiting_storyboard_confirm"}


def _apply_copywriting(project, text: str):
    """把用户确认的文案写回项目（镜像 storyboard.confirm_plan 的逻辑）。"""
    text = (text or "").strip()
    cw = _parse_cw(text, project.request.get("duration_s"))
    if not cw["paragraphs"]:
        cw = {"titles": cw["titles"], "hashtags": cw["hashtags"],
              "paragraphs": [{"idx": 1, "text": text,
                              "duration_s": project.request.get("duration_s", 60)}]}
    # 兜底沿用旧标题/标签时必须清洗：历史脏数据里它们也带 JSON 尾巴
    if cw["titles"] == ["无标题"] and (project.copywriting or {}).get("titles"):
        cw["titles"] = clean_titles(project.copywriting["titles"]) or cw["titles"]
    if not cw["hashtags"] and (project.copywriting or {}).get("hashtags"):
        cw["hashtags"] = clean_hashtags(project.copywriting["hashtags"])
    project.copywriting = cw
    project.script = parse_script(cw)
    project.plan_version += 1
    project.plan_id = f"plan_{project.project_id}_v{project.plan_version}"
    project.storyboard = {}
    project.segment_tasks = []
    # 配乐选择与旁白文案无关：保留用户已选的 BGM（和参考音色一样），
    # 只把成片/镜头作废。重做分镜后不用再让用户重新选一遍配乐。
    project.render_tasks = []
    project.render = {"status": "none", "version": (project.render or {}).get("version", 0)}
    project.final_video = {"status": "none", "url": "", "preview_url": "",
                           "duration_s": 0,
                           "resolution": project.request.get("resolution", "1080p"),
                           "aspect_ratio": project.request.get("aspect_ratio", "9:16")}
    # 注意：这里必须是 waiting_confirm（回到「待确认文案」），而不是 plan_confirmed。
    # 编排者 edit_copywriting 直接复用本函数，改完后项目停在文案这一步；若写成
    # plan_confirmed，用户点「确认文案」会被 /agent/copywriting/confirm 的状态守卫
    # （只认 waiting_confirm/failed）以 409 挡死，对话就卡住了。
    project.status, project.progress, project.message = "waiting_confirm", 15, "文案已更新，可继续修改或确认"
    project.dump()


# ── 阶段④：分镜确认 + 音色/BGM ──

async def run_storyboard_confirm(project, provider, shots_patch: list[dict]):
    """应用分镜修改（画面 prompt / 旁白 / 时长）→ 输出音色与配乐选择卡。"""
    if shots_patch:
        _apply_shot_patches(project, shots_patch)

    async for text in _narrate(
        provider,
        "分镜确认了。下一步是选参考音色和背景音乐，每条音色和 BGM 都能试听，"
        "也可以生成或上传用户自己的音色。用一句话说明。",
        "分镜定了。接下来选个参考音色，再定一下背景音乐（也可以不要）；每条都能试听，"
        "预设不合适还能生成或上传自己的音色。",
    ):
        yield {"type": "narration", "text": text}

    media = media_payload(project)
    yield {"type": "media", **media}
    yield {"type": "done", "status": "awaiting_media_confirm"}


def _apply_shot_patches(project, shots_patch: list[dict]):
    """把每镜头的画面/旁白/时长修改写回分镜，并作废对应 Segment。"""
    for patch in shots_patch:
        shot_id = patch.get("shot_id")
        shot = workflow._find_shot(project, shot_id)
        if shot is None:
            continue
        changed = False
        for field in ("prompt", "narration", "subject", "background", "shot_size"):
            if field in patch and patch[field] is not None and patch[field] != shot.get(field):
                shot[field] = patch[field]
                changed = True
        if "duration_s" in patch and patch["duration_s"]:
            try:
                duration = int(patch["duration_s"])
                if duration != shot.get("duration_s"):
                    shot["duration_s"] = duration
                    changed = True
            except (TypeError, ValueError):
                pass
        if changed:
            # 该镜头所属 Segment 标 stale；时长变化则全量重排 Segment。
            segment = segment_planner.segment_for_shot(project.storyboard, shot_id)
            if segment and "duration_s" in patch and patch["duration_s"]:
                try:
                    project.storyboard = segment_planner.attach_segment_plan(project.storyboard)
                    for s in project.storyboard.get("segments", []):
                        s["status"] = "stale" if project.segment_tasks else "pending"
                except Exception:
                    pass
            elif segment:
                for target_id in shot.get("segment_ids") or [segment["segment_id"]]:
                    seg = segment_planner.find_segment(project.storyboard, target_id)
                    if seg:
                        seg["status"] = "stale"
    workflow._invalidate_render(project)
    project.status, project.progress = "waiting_storyboard_confirm", 40
    project.message = "分镜已修改，需要重新生成镜头"
    project.dump()


# ── 阶段⑤：音色/BGM 确认 → 逐镜头生成 ──

async def run_media_confirm(project, provider, voice_id: str | None, bgm_id: str | None,
                            explicit_none: bool = False,
                            candidate_task_id: str | None = None):
    """应用音色/BGM 选择 → 生成全部 Segment（轮询进度）→ video_ready。

    音色来源三种：预设（voice_id）、项目里已生成的自定义候选（candidate_task_id，
    或候选/上传音色在音色库里的 voice_id）、无（仅 quick 模式允许）。
    """
    try:
        voice = resolve_voice(project, voice_id, candidate_task_id)
    except ValueError as exc:
        yield {"type": "error", "message": str(exc)}
        yield {"type": "done", "status": "failed"}
        return

    _apply_voice(project, voice)
    _apply_bgm(project, bgm_id, explicit_none)

    async for text in _narrate(
        provider,
        "音色和配乐都定了。接下来逐镜头生成视频。用一句话说明要开始生成。",
        "好，音色和配乐定了，我开始逐镜头生成视频，会需要几分钟。",
    ):
        yield {"type": "narration", "text": text}

    gen_started_at = int(time.time() * 1000)
    yield {"type": "phase", "text": "逐镜头生成视频", "started_at": gen_started_at}
    async for event in _generate_segments(project, started_at=gen_started_at):
        yield event


def _preset_voice(selected: dict) -> dict:
    return {
        "source": "preset", "voice_id": selected["voice_id"], "name": selected["name"],
        "description": selected["description"], "reference_path": selected["local_path"],
        "preview_url": selected["preview_url"], "reference_sha256": selected["sha256"],
    }


def resolve_voice(project, voice_id: str | None,
                  candidate_task_id: str | None = None) -> dict | None:
    """把界面上的选择解析成可注入 Seedance 的参考音色。

    解析顺序：候选任务 → 预设 → 用户音色库（含上传/历史候选）→ 本项目候选结果。
    解析不出来就抛 ValueError，让前端看到明确原因，而不是静默退回某个音色。
    """
    if candidate_task_id:
        task = P.load_voice_task(candidate_task_id)
        if task is None or task.project_id != project.project_id:
            raise ValueError("自定义音色候选不存在，请重新生成")
        if task.status != "completed" or (task.result or {}).get("status") != "candidate_ready":
            raise ValueError("自定义音色候选还没生成完成，请稍候再试")
        return _public_voice_detailed(task.result)

    if not voice_id:
        if project.request.get("mode") == "quick":
            return None  # 仅视频模式没有旁白，不需要参考音色
        raise ValueError("请先选择参考音色")

    preset = media_catalog.find_voice(voice_id)
    if preset:
        return _preset_voice(preset)

    if P.STORAGE is not None:
        try:
            found = P.STORAGE.voice_for_selection(project.username, voice_id)
        except FileNotFoundError as exc:
            raise ValueError(str(exc)) from exc
        if found:
            return found

    # 候选刚生成完、还没进素材库索引时仍可确认（例如文件存储模式）。
    for task_id in reversed(project.voice_tasks):
        task = P.load_voice_task(task_id)
        if task is None or task.status != "completed":
            continue
        if (task.result or {}).get("voice_id") == voice_id:
            return _public_voice_detailed(task.result)

    raise ValueError("音色不存在或已删除，请重新选择")


def _public_voice_detailed(voice: dict) -> dict:
    """候选结果里带内部路径；注入项目时只保留需要的字段。"""
    return {
        "source": voice.get("source", "custom"),
        "voice_id": voice.get("voice_id", ""),
        "name": voice.get("name", "自定义音色"),
        "description": voice.get("description", ""),
        "reference_path": voice.get("reference_path", ""),
        "preview_url": voice.get("preview_url", ""),
        "reference_sha256": voice.get("reference_sha256", ""),
        **({"analysis": voice["analysis"]} if voice.get("analysis") else {}),
    }


def _apply_voice(project, voice: dict | None):
    """写入参考音色；重复确认同一个声音只刷新展示信息，不作废已生成素材。"""
    if not voice:
        return
    current = project.voice or {}
    same_reference = (
        current.get("status") == "selected"
        and bool(current.get("reference_sha256"))
        and current.get("reference_sha256") == voice.get("reference_sha256")
    )
    if same_reference:
        project.voice = {**current, **voice}
        P.recompute_project_status(project)
        project.dump()
        return

    version = int(current.get("version", 0)) + 1
    project.voice = {"status": "selected", "version": version, **voice}
    for segment in project.storyboard.get("segments", []):
        if project.segment_tasks:
            segment["status"] = "stale"
    workflow._invalidate_render(project)
    if project.storyboard.get("segments"):
        project.status, project.progress, project.message = (
            "waiting_storyboard_confirm", 40, "参考音色已确认，可生成或重新生成镜头")
    project.dump()


def _apply_bgm(project, bgm_id: str | None, explicit_none: bool):
    version = int((project.music or {}).get("version", 0)) + 1
    recommendation = (project.music or {}).get("recommendation")
    recommendation_status = (project.music or {}).get("recommendation_status", "none")
    if explicit_none or not bgm_id:
        project.music = {"status": "explicit_none", "version": version,
                         "recommendation_status": recommendation_status,
                         "recommendation": recommendation, "selected": None}
    else:
        selected = media_catalog.find_bgm(bgm_id)
        if not selected:
            project.music = {"status": "explicit_none", "version": version,
                             "recommendation_status": recommendation_status,
                             "recommendation": recommendation, "selected": None}
        else:
            project.music = {"status": "selected", "version": version,
                             "recommendation_status": recommendation_status,
                             "recommendation": recommendation, "selected": selected}
    # BGM 是成片混音的输入：换了配乐，旧成片就不再对应当前项目状态，
    # 必须退出「已完成」，否则 UI/agent 会以为成片还能直接复用（用户说「再合成」就卡住）。
    workflow._invalidate_render(project)
    P.recompute_project_status(project)
    project.dump()


async def _generate_segments(project, started_at: int | None = None):
    """创建 Segment 生成任务并轮询到完成（心跳进度）。

    started_at 由调用方传入：进度必须和上面那条 phase 用同一个起点，
    否则第一次 progress 会把前端已经走了几秒的计时重置回 0。
    """
    started_at = started_at or int(time.time() * 1000)
    segments = project.storyboard.get("segments", [])
    segment_ids = [s["segment_id"] for s in segments]
    if not segment_ids:
        yield {"type": "error", "message": "Storyboard 尚未生成动态 Segment"}
        yield {"type": "done", "status": "failed"}
        return

    # 同一批镜头正在生成时不允许再提交一批：上一轮中途出错（如 SSE 断了）后
    # 前端按钮会重新可点，重复提交等于对同样几个镜头重复扣费。
    busy = P.active_segment_ids(project) & set(segment_ids)
    if busy:
        yield {"type": "error",
               "message": f"镜头 {'、'.join(sorted(busy))} 还在生成中，"
                          "现在重复提交会重复扣费，等它跑完（或刷新页面查看结果）再试"}
        yield {"type": "done", "status": project.status}
        return

    tid = workflow._new_id("st")
    snapshot = {
        "segments": segment_ids,
        "plan_version": project.plan_version,
        "storyboard_version": project.storyboard.get("storyboard_version", 3),
        "voice_version": project.voice.get("version"),
        "voice_reference_sha256": project.voice.get("reference_sha256"),
        "reference_version": project.reference_version,
        "generate_video": True,
    }
    task = P.SegmentTask(tid, project.project_id, "batch", snapshot)
    task.init_segments([workflow._find_segment(project, s) for s in segment_ids])
    P.SEGMENT_TASKS[tid] = task
    project.segment_tasks.append(tid)
    project.status, project.progress, project.message = "generating", 45, "Shot 视频生成中"
    project.interrupted_stage = "generating"  # 进程此刻挂掉的话，重试要能落到这个阶段
    task.dump(), project.dump()

    bg = asyncio.ensure_future(workflow._run_segment_task(project, task, segment_ids))
    while not bg.done():
        await asyncio.sleep(2)
        done = sum(1 for item in task.segments if item.get("status") in ("completed", "failed"))
        yield {"type": "progress",
               "text": f"镜头生成 {done}/{len(task.segments)}",
               "started_at": started_at}
    exc = bg.exception()
    if exc is not None:
        yield {"type": "error", "message": f"{type(exc).__name__}: {exc}"}
        yield {"type": "done", "status": "failed"}
        return

    P.recompute_project_status(project)
    if project.status == "video_ready":
        # 重试成功后把「服务中断」标记清掉，否则工作台会一直提示可以「继续创作」
        project.interrupted_stage = None
    project.dump()
    # 逐镜头结果单独成卡：4/4 只代表都跑完了，失败镜头的原因要能看见并单独重试
    items = public_segment_results(project)
    yield {
        "type": "segments",
        "items": items,
        "completed": sum(1 for item in items if item["status"] == "completed"),
        "failed": sum(1 for item in items if item["status"] == "failed"),
    }
    status = project.status
    if status == "video_ready":
        async for text in _narrate(
            model_client.load_config(),
            "全部镜头都生成好了。下一步是合成最终成片。用一句话告诉用户。",
            "镜头都生成好了，最后把它们拼成成片。",
        ):
            yield {"type": "narration", "text": text}
        yield {"type": "done", "status": "video_ready"}
    else:
        yield {"type": "narration",
               "text": project.message or "镜头生成没有完全成功，可以重试失败的镜头。"}
        yield {"type": "done", "status": status}


# ── 阶段⑥：合成成片 ──

async def run_render(project, provider):
    """合成最终成片（轮询）→ 输出成片播放卡。"""
    async for text in _narrate(
        provider,
        "开始合成最终成片（拼接原生音视频 + 混入 BGM）。用一句话说明。",
        "开始合成成片，把原生音视频拼起来，再混进配乐。",
    ):
        yield {"type": "narration", "text": text}

    all_ids = [s["segment_id"] for s in project.storyboard.get("segments", [])]
    tid = workflow._new_id("rt")
    request = {"segment_ids": all_ids,
               "voice_version": project.voice.get("version"),
               "voice_reference_sha256": project.voice.get("reference_sha256"),
               "music_version": project.music.get("version")}
    task = P.RenderTask(tid, project.project_id, request)
    P.RENDER_TASKS[tid] = task
    project.render_tasks.append(tid)
    project.render = {"status": "rendering",
                      "version": (project.render or {}).get("version", 0), "task_id": tid}
    project.status, project.progress, project.message = "composing", 90, "正在合成最终成片"
    project.interrupted_stage = "composing"  # 合成中挂掉的话，重试要落在合成这一步
    task.dump(), project.dump()

    render_started_at = int(time.time() * 1000)
    yield {"type": "phase", "text": "合成最终成片", "started_at": render_started_at}
    bg = asyncio.ensure_future(workflow._run_render_task(project, task))
    while not bg.done():
        await asyncio.sleep(2)
        yield {"type": "progress",
               "text": "正在拼接画面与音轨、生成双版本",
               "started_at": render_started_at}
    exc = bg.exception()
    if exc is not None:
        yield {"type": "error", "message": f"{type(exc).__name__}: {exc}"}
        yield {"type": "done", "status": "failed"}
        return

    P.recompute_project_status(project)
    if project.status == "completed":
        project.interrupted_stage = None
    project.dump()
    if project.status == "completed":
        yield {"type": "final", "video": project.to_dict().get("final_video", {})}
        async for text in _narrate(
            provider,
            "成片已经生成好了，可以预览和下载。用一句话告诉用户。",
            "成片好了，可以预览、下载，也可以继续调混音。",
        ):
            yield {"type": "narration", "text": text}
        yield {"type": "done", "status": "completed"}
    else:
        yield {"type": "error", "message": project.message or "合成失败，可重试"}
        yield {"type": "done", "status": project.status}
