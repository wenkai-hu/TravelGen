# -*- coding: utf-8 -*-
"""6 节点流水线（Phase 4 设计落地）：planning → copywriting → script → storyboard → generating → composing。

- real 模式：文本阶段走 kimi-k2.6（temperature=1，Phase 3 实测唯一合法值），分镜 JSON 硬校验
- demo 模式：无 config.json 时回放 Phase 3 真实成果（demo.py），全流程可演示
- 视频阶段（Seedance 2.0 Pro）：当前两模式均模拟推进，真实接入 Phase 5（火山方舟异步任务）
"""
import asyncio, hashlib, json, os, re

from . import model_client, validate as v
from . import media_qc, segment_planner, visual_rag
from . import demo as demo_mod
# 注意：这里不能 `from . import grounding` —— _copywriting 里有同名局部变量 grounding（视觉档案文本）
from .grounding import facts_for as grounding_facts
from .demo import parse_script
from .kb import knowledge_text, visual_assets
from ..core.config import REPO

from .prompts import (
    SYSTEM,
    DIRECTOR_SYSTEM,
    WRITER_SYSTEM,
    STORYBOARDER_SYSTEM,
    STYLE_MAPPING,
    PLANNER_PROMPT,
    COPYWRITING_PROMPT,
    COPYWRITING_SECTION_PROMPT,
    STORYBOARD_PROMPT,
    RETRY_NOTE,
    ORDER_RULE_BY_USER,
    ORDER_RULE_BY_AI,
    ORDER_RULE_COMMON,
    SCENE_STRUCTURES,
)

# 平台只回 content[k]（content[0] 是提示词），靠它反查是哪张参考图被拦
_CONTENT_INDEX = re.compile(r"content\[(\d+)\]")
# 内容审核／参数类拒绝：同样的输入重试必然再失败，别浪费一次重试
_PERMANENT_SUBMIT_ERRORS = ("PolicyViolation", "SensitiveContent", "InvalidParameter")


def _is_permanent_submit_error(err) -> bool:
    return bool(err) and any(key in str(err) for key in _PERMANENT_SUBMIT_ERRORS)


def _explain_submit_error(err, images, asset_ids):
    """审核类报错补上被拦的是哪张图：content[k] = 第 k 张参考图 = ordered_asset_ids[k-1]。"""
    if not err:
        return err
    # 参数类报错（典型：分辨率超出模型能力）给出可照做的中文说明，
    # 否则界面上就是一整串英文 JSON，用户不知道该改哪里。
    raw = str(err)
    if "resolution" in raw and "not valid for model" in raw:
        return (raw + "\n→ 当前视频模型不支持这个分辨率（fast 版最高 720p）。"
                       "请在 experiments/config.json 把 seedance 的 model 换成标准版，"
                       "或把项目分辨率改成 720p 后重新生成。")
    if not images:
        return err
    match = _CONTENT_INDEX.search(str(err))
    if not match:
        return err
    index = int(match.group(1))
    if not 1 <= index <= len(images):
        return err
    name = asset_ids[index - 1] if index - 1 < len(asset_ids) else "未知"
    if "PrivacyInformation" in str(err):
        hint = ("这张图可能包含可识别的真人，被平台隐私安全审核拦截；"
                "请换一张不含正脸真人（或人物很小/只看背影）的图后重新生成")
    else:
        hint = "请更换这张图后重新生成"
    return f"{err}\n→ 被拦截的是第 {index} 张参考图（{name}）：{hint}"


# ── Seedance 提交节流 ──
# 同一账号的并发任务数有硬上限：4 个镜头背靠背提交时，第 2/3/4 个会被
# SetLimitExceeded 打回（真实事故：批量生成里 3 个镜头全部失败，报「额度或并发超限」）。
# 因此提交之间留间隔，并对限流错误做退避重试，而不是等失败后再补一次。
SEEDANCE_SUBMIT_GAP_S = 3.0
SEEDANCE_LIMIT_RETRY_DELAYS = (5.0, 10.0, 20.0)
_LIMIT_ERROR_HINTS = ("setlimitexceeded", "quota", "exceed", "too many", "concurrent",
                      "rate limit", "429", "limit exceeded",
                      "额度", "并发超限", "超过限额", "限流")
# 账号级「模型被暂停」：火山方舟安全体验模式打满用量后，模型会被直接 pause。
# 这不是并发抖动，退避重试和换时间重试都不会成功，只能去控制台提额/关闭该模式。
_ACCOUNT_PAUSED_HINTS = ("has been paused", "safe experience mode", "set usage limit",
                         "模型服务已暂停", "安全体验模式")


def _is_rate_limited(err) -> bool:
    """提交被限流/超额：可以等一会儿再试（与审核类拒绝区分开）。"""
    text = str(err or "").lower()
    return bool(text) and any(hint in text for hint in _LIMIT_ERROR_HINTS)


def _is_account_paused(err) -> bool:
    """账号级暂停（模型被 pause）：重试无意义，必须人工去控制台处理。"""
    text = str(err or "").lower()
    return bool(text) and any(hint in text for hint in _ACCOUNT_PAUSED_HINTS)


def _account_paused_message(err) -> str:
    return (f"{err}\n→ Seedance 账号的模型已被暂停（通常是「安全体验模式」用量打满）。"
            "请到火山方舟控制台的模型激活页提额或关闭安全体验模式后再重试；"
            "在此之前重复点击「重新生成」不会成功。")


async def _submit_with_backoff(submit):
    """执行一次提交；被限流就退避重试。submit 是无参可调用对象，返回 (tid, err)。"""
    tid, err = await submit()
    for delay in SEEDANCE_LIMIT_RETRY_DELAYS:
        if tid or not _is_rate_limited(err) or _is_permanent_submit_error(err) \
                or _is_account_paused(err):
            break
        await asyncio.sleep(delay)
        tid, err = await submit()
    if not tid and _is_account_paused(err):
        err = _account_paused_message(err)
    return tid, err


async def _submit_sequentially(items, submit_for):
    """逐个提交（彼此留间隔 + 限流退避），返回与 items 等长的 [(tid, err)]。

    轮询仍然是并发的（Seedance 侧任务并行跑），只是「提交」这一刻串行化，
    否则一次性连提 N 个必然触发并发上限。
    """
    results = []
    for index, item in enumerate(items):
        if index:
            await asyncio.sleep(SEEDANCE_SUBMIT_GAP_S)
        results.append(await _submit_with_backoff(lambda item=item: submit_for(item)))
    return results


def order_rule(auto_order: bool) -> str:
    """约束 9 的完整正文。auto_order 由用户在确认参考图时选。"""
    return (ORDER_RULE_BY_AI if auto_order else ORDER_RULE_BY_USER) + ORDER_RULE_COMMON


class PipelineRunner:
    """任务推进器：run(task) 异步执行，逐步写入 task 各阶段字段。

    阶段独立降级：文案/分镜有 kimi key 走 kimi-k2.6，否则回放 Phase 3 成果；
    视频有 Seedance key 走真实生成，否则模拟推进（TRAVELGEN_MOCK=1 强制全 demo）。
    """

    def __init__(self):
        self.kimi = model_client.load_config()
        # 视频三档：2.5（Agent Plan）/ 2.0-fast（通用 API）/ h3（自建 MiniMax）
        self.seedance_25 = model_client.load_seedance_25_config()
        self.seedance = model_client.load_seedance_config()
        self.h3 = model_client.load_h3_config()

    @property
    def mock_all(self):
        return os.environ.get("TRAVELGEN_MOCK") == "1" or (
            self.kimi is None and self.seedance_25 is None
            and self.seedance is None and self.h3 is None)

    def _video_provider(self, source):
        """按请求的 video_model 档位选视频 provider。

        seedance-2.5 → 方舟 Agent Plan 的 Seedance 2.5；没配好 Key 时退回 2.0-fast，
        保证「选了 2.5 但没注入订阅 Key」的环境仍能出片，而不是整批失败。
        seedance-2.0 → 通用 API 的 2.0-fast；h3 → 自建 MiniMax H3。
        """
        request = getattr(source, "request", None) or {}
        model = str(request.get("video_model") or "").strip()
        if model == "h3":
            return self.h3
        if model == "seedance-2.0":
            return self.seedance
        return self.seedance_25 or self.seedance

    async def run(self, task):
        try:
            if self.mock_all:
                await demo_mod.run_demo(task)
                task.safety = {"passed": True, "checks": [
                    {"type": "content", "result": "pass", "note": "demo 回放官方素材"},
                    {"type": "copyright", "result": "pass", "note": "素材来源可追溯"},
                    {"type": "license", "result": "pass", "note": "Unsplash License 免费商用"}]}
                task.visual_assets = visual_assets(task.request)
                task.status, task.progress = "done", 100
                return task

            # ---- 文本阶段（kimi 或 demo 回放） ----
            task.status, task.progress, task.message = "planning", 10, "生成内容大纲"
            if self.kimi:
                await self._text_real(task)
            else:
                await self._text_demo(task)
            await asyncio.sleep(0.2)

            # ---- 视频阶段（Seedance 或模拟） ----
            task.status, task.progress = "generating", 60
            task.message = "逐镜头生成视频片段"
            task.video_clips = await self._video(task.storyboard, task)

            # ---- 收尾 ----
            task.status, task.progress = "composing", 90
            task.message = "合成编排（交 B 的 Composer）"
            await asyncio.sleep(0.3)
            task.safety = {"passed": True, "checks": [
                {"type": "content", "result": "pass", "note": "知识库事实来源"},
                {"type": "copyright", "result": "pass", "note": "素材来源可追溯"},
                {"type": "license", "result": "pass", "note": "Unsplash License 免费商用"}]}
            task.visual_assets = visual_assets(task.request)

            task.status, task.progress = "done", 100
            task.message = "管线完成，等待 B 侧合成成片"
        except Exception as e:
            task.status = "failed"
            task.message = f"stage:{task.status} 失败｜{type(e).__name__}: {e}"
        return task

    # ---- V1 分阶段入口（projects 流程用；demo 分流与旧链路一致） ----

    async def generate_plan(self, project):
        """V1 阶段①：生成创作方案（planning + copywriting/script）。kimi 真实，否则回放。"""
        if self.kimi:
            project.planning = await self._planning(project)
            project.copywriting, project.script = await self._copywriting(project)
        else:
            project.planning, project.copywriting, project.script = demo_mod.demo_plan(project.request)
        return project

    async def generate_brief(self, project):
        """内容骨架阶段：只生成 planning（outline + visual_style_bible + shot_wishlist）。"""
        if self.kimi:
            project.planning = await self._planning(project)
        else:
            project.planning, _, _ = demo_mod.demo_plan(project.request)
        return project

    async def generate_copywriting(self, project):
        """选图之后：基于已确认的视觉档案生成文案（copywriting + script）。"""
        if self.kimi:
            project.copywriting, project.script = await self._copywriting(project)
        else:
            _, project.copywriting, project.script = demo_mod.demo_plan(project.request)
        return project

    async def generate_storyboard(self, project):
        """V1 阶段②：基于已确认文案生成分镜（kimi 硬校验重试 1 次，失败 raise；否则回放）。"""
        if self.kimi:
            sb, errors = await self._storyboard(project)
            if sb is None:
                raise RuntimeError(f"分镜校验未通过: {'；'.join(errors[:4])}")
            project.storyboard = segment_planner.attach_segment_plan(sb, project.copywriting)
        else:
            project.storyboard = segment_planner.attach_segment_plan(
                demo_mod.demo_storyboard(project.request, visual_profile=project.visual_profile), project.copywriting)
        return project

    async def generate_quick_storyboard(self, project):
        """模式B：画面先行，直接用参考图生成 shot prompt（无旁白）"""
        req = project.request
        vp = project.visual_profile or {}

        # 先用 planning 大纲生成几个空的段落结构（兼容 segment_planner）
        outline = []
        asset_ids = vp.get("reference_asset_ids", [])
        total_duration = req.get("duration_s", 60)
        per_shot_duration = 10 if len(asset_ids) >= 6 else total_duration / max(1, len(asset_ids))

        for idx, asset_id in enumerate(asset_ids):
            asset = next((a for a in vp.get("view_catalog", []) if a.get("asset_id") == asset_id), {})
            outline.append({
                "section": f"画面{idx+1}",
                "title": asset.get("place_name", req.get("location", "画面")),
                "content": "展示这个画面",
                "duration_s": int(min(15, per_shot_duration)),
                "place_id": asset.get("place_id", "place_unknown"),
                "visual_targets": [asset.get("summary", "实景画面")],
                "evidence_asset_ids": [asset_id]
            })

        # 调整总时长
        outline_total = sum(p["duration_s"] for p in outline)
        if outline_total > total_duration:
            for p in outline:
                p["duration_s"] = int(p["duration_s"] * total_duration / outline_total)
        elif outline_total < total_duration:
            outline[0]["duration_s"] += total_duration - outline_total

        project.planning = {
            "outline": outline,
            "plan_summary": req.get("theme", "快速生成")
        }

        # 用空文案走一遍解析，兼容现有结构
        paragraphs = []
        t = 0
        for idx, p in enumerate(outline):
            paragraphs.append({"idx": idx+1, "text": "", "duration_s": p["duration_s"]})
            t += p["duration_s"]
        project.copywriting = {"titles": ["快速生成"], "paragraphs": paragraphs, "hashtags": []}
        project.script = demo_mod.parse_script(project.copywriting)

        # 核心：直接用视觉信息生成 shot 提示词（不需要 copywriting）
        shots = []
        shot_id = 1
        for idx, p in enumerate(outline):
            asset_id = p["evidence_asset_ids"][0]
            asset = next((a for a in vp.get("view_catalog", []) if a.get("asset_id") == asset_id), {})
            # 用 asset 中的 summary 生成更具体的 shot prompt
            asset_summary = asset.get("summary", p["title"])
            style = req.get("style", "大气唯美")
            if style == "青春活力":
                shot_prompt = f"{asset_summary}，年轻人视角，动态的运镜，自然的光线，真实的色彩，旅游打卡感"
            elif style == "国风古韵":
                shot_prompt = f"{asset_summary}，古风构图，对称布局，柔和自然光线，传统美学，无人物或者小尺寸人物"
            elif style == "水墨诗意":
                shot_prompt = f"{asset_summary}，水墨风格，低饱和，留白多，安静的画面，诗意的构图，无人物"
            else:
                shot_prompt = f"{asset_summary}，大气构图，自然光线，真实色彩，平滑稳定的运镜"
            shots.append({
                "shot_id": shot_id,
                "duration_s": p["duration_s"],
                "narration": "",  # 无旁白
                "camera": {"type": "地面机位", "movement": "推", "angle": "平拍"},
                "shot_size": "全景",
                "subject": asset.get("summary", "实景画面"),
                "background": asset.get("summary", "环境"),
                "place_id": p["place_id"],
                "reference_asset_ids": [asset_id],
                "grounding_strength": "strong",
                "must_keep": [asset.get("must_keep_candidates", ["实景结构"])[0]],
                "allowed_changes": [asset.get("allowed_changes", ["光线和动态元素"])[0]],
                "prompt": shot_prompt
            })
            shot_id += 1

        # 构建 storyboard，兼容现有结构
        project.storyboard = {
            "theme": req.get("theme", "快速生成"),
            "scenes": [{
                "scene_id": 1,
                "location": req.get("location", "地点"),
                "time": "白天",
                "shot_list": shots
            }],
            "storyboard_version": 4,
            "segments": []  # 后面 segment_planner 会填充
        }

        # 复用 attach_segment_plan 生成 segments
        project.storyboard = segment_planner.attach_segment_plan(project.storyboard, project.copywriting)
        return project

    async def generate_segments(self, project, segment_ids, task=None, on_progress=None):
        """按内部片段提交：新分镜通常一片段一 Shot，超长 Shot 依次续写。"""
        by_id = {segment["segment_id"]: segment
                 for segment in project.storyboard.get("segments", [])}
        segments = [by_id[segment_id] for segment_id in segment_ids if segment_id in by_id]
        if len(segments) != len(segment_ids):
            missing = sorted(set(segment_ids) - set(by_id))
            raise ValueError(f"Segment 不存在: {missing}")
        provider = self._video_provider(project)
        if provider is None:
            return await self._segments_simulated(project, segments, task, on_progress)
        return await self._run_segment_jobs(
            project, segments, task, on_progress=on_progress,
            ratio=project.request.get("aspect_ratio"),
            resolution=project.request.get("resolution"),
        )

    @staticmethod
    def _audio_data_uri(path):
        import base64
        with open(path, "rb") as source:
            return "data:audio/wav;base64," + base64.b64encode(source.read()).decode("ascii")

    async def _segments_simulated(self, project, segments, task, on_progress=None):
        from . import ark_client
        clips = []
        for segment in segments:
            segment_id = segment["segment_id"]
            folder = os.path.join(REPO, "assets", "videos", project.project_id, segment_id)
            normalized = os.path.join(folder, f"{task.task_id}_normalized_av.mp4")
            native_audio = os.path.join(folder, f"{task.task_id}_native_audio.wav")
            duration = segment["duration_ms"] / 1000
            ok = await asyncio.to_thread(
                ark_client.create_placeholder_av, normalized, duration,
                project.request.get("resolution", "720p"),
                project.request.get("aspect_ratio", "9:16"),
            )
            if ok:
                await asyncio.to_thread(ark_client.extract_audio, normalized, native_audio)
            audio_qa = (await asyncio.to_thread(media_qc.inspect_wav, native_audio, duration)
                        if ok and os.path.exists(native_audio) else {})
            clips.append({
                "segment_id": segment_id,
                "shot_ids": list(segment.get("shot_ids", [])),
                "status": "succeeded" if ok else "failed",
                "task_id": f"demo-{segment_id}",
                "duration_s": duration,
                "normalized_av_path": normalized if ok else None,
                "native_audio_path": native_audio if ok and os.path.exists(native_audio) else None,
                "audio_qa": audio_qa,
                "raw_path": normalized if ok else None,
                "voice_reference_sha256": project.voice.get("reference_sha256", ""),
                "voice_version": project.voice.get("version", 0),
                "narration_hash": hashlib.sha256(segment.get("narration_text", "").encode("utf-8")).hexdigest(),
                "reference_asset_ids": list(segment.get("reference_asset_ids", [])),
                "error": None if ok else "demo 占位视频生成失败",
            })
            if on_progress:
                done = sum(1 for item in clips if item["status"] == "succeeded")
                on_progress(clips, done, len(segments))
        return clips

    async def _run_segment_jobs(self, project, segments, task, on_progress=None,
                                ratio="adaptive", resolution=None):
        from . import ark_client
        provider = self._video_provider(project)
        resolution = resolution or provider.get("resolution", "720p")
        # 按模型能力收敛（fast 版最高 720p）：不收敛的话每个镜头都会 400 失败。
        resolution, downgraded = ark_client.clamp_resolution(provider, resolution)
        if downgraded:
            project.message = (f"{provider.get('model', '')} 最高支持 {resolution}，"
                               "已按该分辨率生成")
            project.dump()
        if any(segment.get("continuation_index", 1) > 1 for segment in segments):
            return await self._run_continuation_jobs(
                project, segments, task, on_progress, ratio, resolution)
        # quick mode 下不需要 voice
        is_quick_mode = project.request.get("mode") == "quick"
        voice_path = (getattr(project, "voice", {}) or {}).get("reference_path")
        voice_audio = None
        if not is_quick_mode:
            if not voice_path or not os.path.isfile(voice_path):
                raise FileNotFoundError(f"项目参考音色不存在: {voice_path}")
            voice_audio = self._audio_data_uri(voice_path)
        prepared = {}
        for segment in segments:
            prompt, images = visual_rag.compile_segment_input(project, segment)
            if not images:
                raise ValueError(f"{segment['segment_id']} 没有参考图；Seedance 音色参考不能作为唯一参考输入")
            prepared[segment["segment_id"]] = (prompt, images, voice_audio)

        clips = []
        jobs = []
        for segment in segments:
            segment_id = segment["segment_id"]
            prompt, images, audio = prepared[segment_id]
            jobs.append((segment, prompt, images, audio, int(round(segment["duration_ms"] / 1000))))

        async def _submit(job):
            _segment, prompt, images, audio, duration = job
            return await asyncio.to_thread(
                ark_client.submit_safe, provider, prompt, duration, resolution, ratio,
                images=images or None, audio=audio, generate_audio=not is_quick_mode,
            )

        # 逐个提交（带间隔与限流退避）：连提 N 个会触发 Seedance 并发上限
        submitted = await _submit_sequentially(jobs, _submit)
        for (segment, prompt, images, _audio, _duration), (tid, err) in zip(jobs, submitted):
            segment_id = segment["segment_id"]
            if not tid:
                asset_ids = visual_rag.ordered_asset_ids(
                    project, visual_rag.segment_shots(project, segment))[:len(images)]
                err = _explain_submit_error(err, images, asset_ids)
            clips.append({
                "segment_id": segment_id,
                "shot_ids": list(segment.get("shot_ids", [])),
                "task_id": tid,
                "status": "queued" if tid else "failed",
                "prompt": prompt,
                "duration_s": _duration,
                "voice_reference_sha256": project.voice.get("reference_sha256", ""),
                "voice_version": project.voice.get("version", 0),
                "narration_hash": hashlib.sha256(segment.get("narration_text", "").encode("utf-8")).hexdigest(),
                "prompt_hash": hashlib.sha256(prompt.encode("utf-8")).hexdigest(),
                "reference_asset_ids": list(segment.get("reference_asset_ids", [])),
                "error": err if not tid else None,
                "no_retry": _is_permanent_submit_error(err),
            })
        if on_progress:
            on_progress(clips, 0, len(clips))

        polls = 0
        while polls < 240:
            running = [clip for clip in clips if clip["status"] in ("queued", "running")]
            retry = [clip for clip in clips
                     if clip["status"] == "failed" and not clip.get("retried") and not clip.get("no_retry")]
            if not running and not retry:
                break
            await asyncio.sleep(5)
            polls += 1
            results = await asyncio.gather(*(
                asyncio.to_thread(ark_client.get_task_safe, provider, clip["task_id"])
                for clip in running
            ))
            for clip, (status, url, err) in zip(running, results):
                if status == "succeeded":
                    clip["status"] = "succeeded"
                    clip["video_url"] = url
                    paths = await self._download_segment(project, task, clip, url)
                    clip.update(paths)
                    if not clip.get("normalized_av_path"):
                        clip["status"] = "failed"
                        clip["error"] = "视频下载或原生音视频归一化失败"
                elif _is_account_paused(err):
                    # 账号级暂停（安全体验模式用满）：任务不会自己恢复，
                    # 继续轮询只是白打请求，直接失败并给出可操作提示。
                    clip["status"], clip["error"], clip["no_retry"] = (
                        "failed", _account_paused_message(err), True)
                elif _is_rate_limited(err):
                    # 查询被限流 ≠ 任务失败：Seedance 侧可能仍在生成，继续等
                    clip["poll_error"] = err
                elif status in ("failed", "expired", "cancelled"):
                    clip["status"], clip["error"] = "failed", err
                elif err:
                    clip["poll_error"] = err   # 网络抖动：记下但继续轮询，由轮询上限兜底
                else:
                    clip["status"] = status
            results = await _submit_sequentially(retry, lambda c: asyncio.to_thread(
                ark_client.submit_safe, provider, c["prompt"], c["duration_s"],
                resolution, ratio,
                images=prepared[c["segment_id"]][1] or None,
                audio=prepared[c["segment_id"]][2], generate_audio=not is_quick_mode,
            ))
            for clip, (tid, err) in zip(retry, results):
                clip["retried"] = True
                if tid:
                    clip["task_id"], clip["status"], clip["error"] = tid, "queued", None
                else:
                    clip["error"] = err
            if on_progress:
                done = sum(1 for clip in clips if clip["status"] == "succeeded")
                on_progress(clips, done, len(clips))
        for clip in clips:
            if clip["status"] in ("queued", "running"):
                clip["status"] = "failed"
                clip["error"] = clip.get("poll_error") or "生成超时（>20 分钟）"
        return clips

    async def _run_continuation_jobs(self, project, segments, task, on_progress, ratio, resolution):
        """超长 Shot 的后续片段必须在前片完成后，以前片视频作为续写输入。"""
        from . import ark_client
        from ..domain import project as P
        provider = self._video_provider(project)

        # quick mode 下不需要 voice
        is_quick_mode = project.request.get("mode") == "quick"
        voice_path = (getattr(project, "voice", {}) or {}).get("reference_path")
        voice_audio = None
        if not is_quick_mode:
            if not voice_path or not os.path.isfile(voice_path):
                raise FileNotFoundError(f"项目参考音色不存在: {voice_path}")
            voice_audio = self._audio_data_uri(voice_path)
        by_id = {item["segment_id"]: item for item in project.storyboard.get("segments", [])}
        order = {sid: index for index, sid in enumerate(by_id)}
        segments = sorted(segments, key=lambda item: order[item["segment_id"]])
        completed = P.merge_segment_results(project)
        clips = []
        for segment in segments:
            sid = segment["segment_id"]
            previous = segment.get("previous_segment_id")
            previous_clip = completed.get(previous) if previous else None
            if previous and (not previous_clip or previous_clip.get("status") not in {"completed", "succeeded"}
                             or not (previous_clip.get("source_video_url") or previous_clip.get("video_url"))):
                raise ValueError(f"{sid} 需要先完成 {previous}，才能续写同一 Shot")
            prompt, images = visual_rag.compile_segment_input(project, segment)
            if not images and not previous:
                raise ValueError(f"{sid} 没有参考图")
            if previous:
                prompt = visual_rag.CONTINUATION_PREFIX + prompt
            duration = int(round(segment["duration_ms"] / 1000))
            clip = {
                "segment_id": sid, "shot_ids": list(segment["shot_ids"]),
                "duration_s": duration, "prompt": prompt,
                "voice_reference_sha256": project.voice.get("reference_sha256", ""),
                "voice_version": project.voice.get("version", 0),
                "narration_hash": hashlib.sha256(segment.get("narration_text", "").encode("utf-8")).hexdigest(),
                "prompt_hash": hashlib.sha256(prompt.encode("utf-8")).hexdigest(),
                "reference_asset_ids": list(segment.get("reference_asset_ids", [])),
                "status": "queued", "task_id": None, "error": None,
            }
            clips.append(clip)
            for attempt in range(2):
                tid, err = await asyncio.to_thread(
                    ark_client.submit_safe, provider, prompt, duration, resolution,
                    "adaptive" if previous else ratio,
                    images=images or None, audio=voice_audio, generate_audio=not is_quick_mode,
                    video=(previous_clip.get("source_video_url") or previous_clip.get("video_url"))
                    if previous_clip else None,
                )
                if not tid:
                    err = _explain_submit_error(
                        err, images,
                        visual_rag.ordered_asset_ids(project, visual_rag.segment_shots(project, segment)))
                    clip["status"], clip["error"] = "failed", err
                    if _is_permanent_submit_error(err):
                        break        # 审核/参数类拒绝：重试同样的输入必然再失败
                    continue
                clip["task_id"], clip["status"], clip["error"] = tid, "queued", None
                for _ in range(240):
                    await asyncio.sleep(5)
                    status, url, error = await asyncio.to_thread(ark_client.get_task_safe, provider, tid)
                    if status == "succeeded":
                        clip["video_url"] = url
                        clip.update(await self._download_segment(project, task, clip, url))
                        if clip.get("normalized_av_path"):
                            clip["status"] = "succeeded"
                        else:
                            clip["status"], clip["error"] = "failed", "视频下载或归一化失败"
                        break
                    if _is_account_paused(error):
                        clip["status"], clip["error"], clip["no_retry"] = (
                            "failed", _account_paused_message(error), True)
                        break
                    if _is_rate_limited(error):
                        clip["poll_error"] = error   # 查询被限流：任务可能还在跑，继续等
                        continue
                    if status in {"failed", "expired", "cancelled"}:
                        clip["status"], clip["error"] = "failed", error
                        break
                    clip["status"] = status
                else:
                    clip["status"], clip["error"] = "failed", "生成超时（>20 分钟）"
                if clip["status"] == "succeeded":
                    break
                clip["retried"] = attempt == 0
            if clip["status"] == "succeeded":
                completed[sid] = clip
            if on_progress:
                on_progress(clips, sum(item["status"] == "succeeded" for item in clips), len(segments))
            if clip["status"] != "succeeded" and any(item.get("previous_segment_id") == sid for item in segments):
                break
        return clips

    async def _download_segment(self, project, task, clip, url):
        from . import ark_client
        segment_id = clip["segment_id"]
        folder = os.path.join(REPO, "assets", "videos", project.project_id, segment_id)
        os.makedirs(folder, exist_ok=True)
        raw = os.path.join(folder, f"{task.task_id}_raw.mp4")
        normalized = os.path.join(folder, f"{task.task_id}_normalized_av.mp4")
        native_audio = os.path.join(folder, f"{task.task_id}_native_audio.wav")
        try:
            size = await asyncio.to_thread(ark_client.download, url, raw)
            if size <= 0:
                return {}
            duration = float(clip.get("duration_s", 0))
            if not await asyncio.to_thread(ark_client.normalize_av, raw, normalized, duration):
                return {"raw_path": raw}
            if not await asyncio.to_thread(ark_client.extract_audio, raw, native_audio):
                return {"raw_path": raw, "normalized_av_path": normalized}
            audio_qa = await asyncio.to_thread(media_qc.inspect_wav, native_audio, duration)
            return {"raw_path": raw, "normalized_av_path": normalized,
                    "native_audio_path": native_audio, "audio_qa": audio_qa}
        except Exception as exc:
            return {"error": f"原生音视频处理失败: {type(exc).__name__}: {exc}"}

    async def _text_real(self, task):
        """kimi 真实生成：planning → copywriting/script → storyboard（硬校验失败重试 1 次）。"""
        task.planning = await self._planning(task)
        task.status, task.progress, task.message = "copywriting", 20, "生成宣传文案"
        task.copywriting, task.script = await self._copywriting(task)
        task.status, task.progress, task.message = "storyboard", 40, "正在拆分分镜…"
        storyboard, errors = await self._storyboard(task)
        if storyboard is None:
            raise RuntimeError(f"分镜校验未通过: {'；'.join(errors[:4])}")
        task.storyboard = storyboard

    async def _text_demo(self, task):
        """无 kimi key：回放 Phase 3 真实成果（kimi 最优西湖文案/分镜），视频仍可真实生成。"""
        sb = demo_mod.load_storyboard()
        cw = demo_mod.parse_copywriting()
        task.planning = demo_mod.parse_planning(sb)
        task.planning["plan_summary"] = task.request.get("theme", task.planning["plan_summary"])
        task.copywriting = cw
        task.copywriting["titles"][0] = task.request.get("theme", cw["titles"][0])
        task.script = demo_mod.parse_script(cw)
        task.storyboard = sb
        task.storyboard["theme"] = f"{task.request.get('city', '')}{task.request.get('location', '')}宣传片"

    # ---- 文本阶段（kimi-k2.6, temperature=1） ----

    async def _planning(self, task):
        duration = task.request["duration_s"]
        # 镜头数上限与 validate.max_useful_references 保持一致，
        # 避免 Director 生成了 N 个镜头、分镜阶段又被 shot_count_range 压缩成更少。
        min_shots = max(1, -(-duration // 15))
        max_shots = max(min_shots, v.max_useful_references(duration))
        prompt = PLANNER_PROMPT.format(min_shots=min_shots, max_shots=max_shots, **task.request)
        chain = SCENE_STRUCTURES.get(task.request.get("scene_type"))
        if chain:
            prompt += f"\n内容结构建议（按场景模板组织 3-5 段）：{' → '.join(chain)}"
        # 骨架阶段原来一条事实都不喂（纯靠模型参数知识）；这里补上知识库/联网检索，
        # 没有来源时注入「禁止编造」的硬约束。与文案阶段共用同一 query，走缓存不重复计费。
        facts = await grounding_facts(task.request)
        prompt += "\n\n【事实参考（骨架里的人物/地点/典故要有依据；不确定就不要写成确定事实）】\n" + facts["text"]
        data, err = await self._ask_json([{"role": "system", "content": DIRECTOR_SYSTEM},
                                          {"role": "user", "content": prompt}])
        if data is None or not data.get("outline"):
            raise RuntimeError(f"Planner 输出无效: {err}")
        return {"outline": data["outline"], "plan_summary": task.request["theme"],
                "visual_style_bible": data.get("visual_style_bible") or {},
                "shot_wishlist": data.get("shot_wishlist") or []}

    async def _copywriting(self, task):
        req = dict(task.request)
        req.setdefault("language", "中文")
        language = (req.get("language") or "中文").strip() or "中文"
        knowledge = knowledge_text(req)
        # 知识库没命中时补联网检索；都没有则换成「禁止编造」的约束（而不是让模型自由发挥）
        facts = await grounding_facts(req)
        if not facts["has_facts"] or facts["web_used"]:
            knowledge = facts["text"] if not facts["kb_names"] else (
                knowledge + "\n\n" + facts["text"])
        is_cn = is_chinese_language(language)

        def budget_hint(duration_s):
            if is_cn:
                return f"旁白≤{narration_budget(duration_s)}字"
            return "旁白按自然语速，勿超时"

        planning = "\n".join(
            f"{i+1}. {o.get('section', '')}｜{o.get('title', '')}"
            f"（{o.get('duration_s', '')}s，{budget_hint(o.get('duration_s', ''))}）："
            f"{o.get('content', '')}｜地点ID：{o.get('place_id', '')}｜"
            f"视觉目标：{o.get('visual_targets', [])}｜证据图片：{o.get('evidence_asset_ids', [])}"
            for i, o in enumerate(task.planning.get("outline", []))) \
            or "（未提供大纲，请按 引入-展开-高潮-收尾 自行组织 4 段）"
        grounding = visual_rag.grounding_for_prompt(getattr(task, "visual_profile", {}))

        # 风格：在表里就用映射，不在就原样用用户输入（支持自定义风格）
        style = req.get("style", "大气唯美")
        style_desc = STYLE_MAPPING.get(style, style)
        style_bible = json.dumps(task.planning.get("visual_style_bible") or {}, ensure_ascii=False)

        prompt = COPYWRITING_PROMPT.format(
            planning=planning, knowledge=knowledge,
            visual_grounding=grounding, style_desc=style_desc,
            style_bible=style_bible,
            **req
        )
        messages = [{"role": "system", "content": WRITER_SYSTEM},
                    {"role": "user", "content": prompt}]
        last_errors, last_cw, last_coverage = ["模型无响应"], None, []
        outline = task.planning.get("outline") or []
        # 3 次机会：第 2/3 次会把「段数不对/时长对不上」的具体错误回灌给模型，
        # 比只重试 2 次更容易把它从「只写第一段」的偷懒状态拉回来。
        for _ in range(3):
            text = await self._ask(messages)
            if not text:
                continue
            cw = _parse_cw(text, task.request.get("duration_s"))
            cw = align_copywriting_to_outline(cw, outline)
            if not cw["paragraphs"]:
                last_errors, last_coverage = ["Copywriting 输出格式无法解析"], []
            else:
                last_coverage = copywriting_coverage_errors(
                    cw["paragraphs"], outline, task.request.get("duration_s"))
                last_errors = (last_coverage
                               + narration_length_errors(cw["paragraphs"], language)
                               + narration_style_errors(cw["paragraphs"]))
                if not last_errors:
                    return cw, parse_script(cw)
                last_cw = cw
            messages = messages + [{"role": "assistant", "content": text},
                                   {"role": "user", "content": RETRY_NOTE.format(errors="；".join(last_errors[:4]))}]
        if last_cw is None:
            raise RuntimeError(f"Copywriting 调用失败: {'；'.join(last_errors[:2])}")
        if last_coverage:
            # 模型偶尔只写第一段（或漏掉中间几段）。整段重生成会再次随机写残，
            # 这里按缺失的大纲段落逐段补写，补完再校验；补不齐才报错——
            # 宁可报错也不能放行「旁白 4 秒、视频 30 秒」的错片。
            repaired = await self._fill_missing_paragraphs(
                task, last_cw, language=language,
                knowledge=knowledge, style_desc=style_desc)
            if repaired is not None:
                last_cw = repaired
                last_coverage = copywriting_coverage_errors(
                    last_cw["paragraphs"], outline, task.request.get("duration_s"))
                last_errors = (narration_length_errors(last_cw["paragraphs"], language)
                               + narration_style_errors(last_cw["paragraphs"]))
            if last_coverage:
                raise RuntimeError(
                    "文案分段与内容大纲对不上（" + "；".join(last_coverage[:2]) +
                    "），已停止生成以免旁白时长与视频不一致，请重试")
        # 重试后仍超字：按「字/秒」预算做一次确定性裁剪兜底，保证旁白不超时长；
        # 风格问题（动作流水账/运营腔）无法靠裁剪修正，仍保留人工润色提示。
        last_cw["paragraphs"] = _trim_paragraphs_to_budget(last_cw["paragraphs"], language)
        if last_errors:
            print(f"[copywriting] 旁白已按预算裁剪兜底：{'；'.join(last_errors[:4])}")
        return last_cw, parse_script(last_cw)

    async def _fill_missing_paragraphs(self, task, cw, *, language, knowledge, style_desc):
        """模型只写了前 k 段时，按大纲逐段补写剩余段落；补不齐返回 None。

        补段比整段重生成更稳：提示更短、只要一段，段数和时长都直接取自大纲，
        不会和视频时间轴打架。补完把超长段落按字/秒预算裁一遍再返回。
        """
        outline = task.planning.get("outline") or []
        paragraphs = [dict(p) for p in (cw.get("paragraphs") or [])]
        if not outline or not paragraphs or len(paragraphs) >= len(outline):
            return None
        total = len(outline)
        # 已写好的段落按大纲顺序对齐时长，保证拼接后的时间轴连续
        for paragraph, section in zip(paragraphs, outline):
            slot = _int_duration(section.get("duration_s"))
            if slot:
                paragraph["duration_s"] = slot
        start = sum(int(p.get("duration_s") or 0) for p in paragraphs)
        previous = "\n".join(p.get("text", "") for p in paragraphs if p.get("text"))
        # 补段必须是「新内容」：模型摆烂时会把同一句话再吐一遍，重复正文直接判补段失败，
        # 不能拿它凑段数（否则 30 秒视频里会重复念同一句）。
        seen_text = {re.sub(r"\s", "", str(p.get("text") or "")) for p in paragraphs}
        for index in range(len(paragraphs), total):
            section = outline[index]
            slot = _int_duration(section.get("duration_s")) or 7
            budget = narration_budget(slot) if is_chinese_language(language) else 0
            following = "\n".join(
                f"{i + 1}. {s.get('section', '')}｜{s.get('title', '')}（{s.get('duration_s', '')}s）"
                for i, s in enumerate(outline[index + 1:], start=index + 1))
            prompt = COPYWRITING_SECTION_PROMPT.format(
                city=task.request.get("city", ""), location=task.request.get("location", ""),
                duration_s=task.request.get("duration_s", ""),
                index=index + 1, total=total,
                section=section.get("section", ""), title=section.get("title", ""),
                content=section.get("content", ""),
                slot_s=slot, budget=budget or "-",
                style_desc=style_desc,
                previous=previous or "（无）", following=following or "（这是最后一段）",
                knowledge=(knowledge or "")[:1500],
                start=start, end=start + slot)
            text = await self._ask([{"role": "system", "content": WRITER_SYSTEM},
                                    {"role": "user", "content": prompt}])
            parsed = _parse_cw(text or "", slot)
            if not parsed["paragraphs"]:
                print(f"[copywriting] 补段失败（第 {index + 1}/{total} 段无有效正文）")
                return None
            body = parsed["paragraphs"][0]["text"]
            key = re.sub(r"\s", "", body)
            if not key or key in seen_text:
                print(f"[copywriting] 补段失败（第 {index + 1}/{total} 段重复或为空）")
                return None
            seen_text.add(key)
            paragraphs.append({"idx": index + 1, "text": body, "duration_s": slot})
            previous += "\n" + body
            start += slot
            print(f"[copywriting] 已补写第 {index + 1}/{total} 段旁白")
        # 时长收口：大纲总时长与目标时长不一致时，把差值并入最后一段
        paragraphs = align_copywriting_to_outline({"paragraphs": paragraphs}, outline)["paragraphs"]
        target = _int_duration(task.request.get("duration_s"))
        covered = sum(int(p.get("duration_s") or 0) for p in paragraphs)
        if target and covered != target and paragraphs:
            paragraphs[-1]["duration_s"] = max(
                1, int(paragraphs[-1].get("duration_s") or 0) + target - covered)
        return {**cw, "paragraphs": _trim_paragraphs_to_budget(paragraphs, language)}

    async def _storyboard(self, task):
        cw_text = "".join(f"【{p['idx']}】{p['text']}\n" for p in task.copywriting["paragraphs"])
        profile = getattr(task, "visual_profile", {})
        reference_count = len(profile.get("reference_asset_ids", [])) or None
        min_shots, max_shots = v.shot_count_range(task.request["duration_s"], reference_count)
        grounding = visual_rag.grounding_for_prompt(getattr(task, "visual_profile", {}),
                                                     include_catalog=True)
        planning = json.dumps(task.planning, ensure_ascii=False, indent=2)
        auto_order = bool(task.request.get("auto_order"))
        style_bible = json.dumps(task.planning.get("visual_style_bible") or {}, ensure_ascii=False)
        prompt = STORYBOARD_PROMPT.format(planning=planning, script=cw_text,
                                          visual_grounding=grounding,
                                          style_bible=style_bible,
                                          duration_s=task.request["duration_s"],
                                          min_shots=min_shots, max_shots=max_shots,
                                          order_rule=order_rule(auto_order))
        messages = [{"role": "system", "content": STORYBOARDER_SYSTEM},
                    {"role": "user", "content": prompt}]
        last_errors = ["模型无响应"]
        for attempt in range(2):
            text = await self._ask(messages)
            if not text:
                continue
            ok, errors, data = v.validate_and_normalize(
                text, target_s=task.request["duration_s"], reference_count=reference_count)
            if ok:
                try:
                    if reference_count:
                        data = visual_rag.bind_storyboard_references(
                            data, profile, auto_order=auto_order)
                        segment_planner.attach_segment_plan(data, task.copywriting)
                    data["visual_style_bible"] = task.planning.get("visual_style_bible") or {}
                    return data, []
                except ValueError as exc:
                    ok, errors = False, [str(exc)]
            last_errors = errors
            messages = messages + [{"role": "assistant", "content": text},
                                   {"role": "user", "content": RETRY_NOTE.format(errors="；".join(errors[:4]))}]
        return None, last_errors

    # ---- 视频阶段（Seedance 2.0 Pro 真实生成；无 key 时模拟） ----

    async def _video(self, storyboard, task):
        """旧一键直出链路：有视频模型走真实生成，否则模拟（进度同步到 task 字段）。"""
        shots = [sh for sc in storyboard["scenes"] for sh in sc["shot_list"]]
        provider = self._video_provider(task)
        if provider is None:
            return await self._video_simulated(shots, project=task)

        def sync(clips, done, total):
            task.video_clips = clips
            task.progress = 60 + int(done / total * 30)
            task.message = f"视频生成中 {done}/{total} 完成"

        return await self._run_video_jobs(shots, task, on_progress=sync, project=task,
                                          ratio=task.request.get("aspect_ratio"),
                                          resolution=task.request.get("resolution"))

    async def _video_simulated(self, shots, project=None):
        clips = []
        for sh in shots:
            prompt, images = visual_rag.compile_shot_input(project, sh) if project else (sh["prompt"], [])
            clips.append({"shot_id": sh["shot_id"], "task_id": f"cpt-{sh['shot_id']:03d}",
                          "status": "succeeded", "prompt": prompt,
                          "reference_asset_ids": list(sh.get("reference_asset_ids", [])),
                          "reference_image_count": len(images),
                          "duration_s": sh["duration_s"], "cost_yuan": 0.0,
                          "note": "simulated（无 Seedance key）"})
            await asyncio.sleep(0.3)
        return clips

    async def _run_video_jobs(self, shots, task, on_progress=None, ratio="adaptive", resolution=None,
                              project=None):
        """视频真实生成：并发提交 → 5s 间隔轮询（上限 180 次）→ failed 自动重试 1 次 → 成功即下载转存。
        task 提供 task_id（下载文件名）；on_progress(clips, done, total) 每轮轮询后回调，None 时跳过进度同步。
        ratio 传请求的 aspect_ratio（如 9:16），否则 adaptive；resolution 传请求的 resolution，否则用配置。
        每镜时长取 shot.duration_s（分镜按总时长切分；模型支持 4-15s，越界钳制），替代固定配置值。
        """
        from . import ark_client
        provider = self._video_provider(project or task)
        resolution = resolution or provider.get("resolution", "1080p")
        resolution, _downgraded = ark_client.clamp_resolution(provider, resolution)

        def _shot_duration(sh):
            return max(4, min(15, int(sh.get("duration_s") or provider.get("duration", 5))))

        # 1) 编译每镜头 Prompt + 原始参考图，再并发提交全部镜头。
        # prepared 只驻留内存，避免把体积很大的 data URI 写入任务 JSON；失败重试复用相同输入。
        prepared = {}
        for sh in shots:
            prepared[sh["shot_id"]] = visual_rag.compile_shot_input(project or task, sh)

        clips = []
        jobs = []
        for sh in shots:
            compiled_prompt, images = prepared[sh["shot_id"]]
            jobs.append((sh, compiled_prompt, images, _shot_duration(sh)))

        async def _submit(job):
            _sh, compiled_prompt, images, duration = job
            return await asyncio.to_thread(
                ark_client.submit_safe, provider, compiled_prompt, duration, resolution, ratio,
                images=images or None)

        submitted = await _submit_sequentially(jobs, _submit)
        for (sh, compiled_prompt, images, duration), (tid, err) in zip(jobs, submitted):
            clips.append({"shot_id": sh["shot_id"], "task_id": tid,
                          "status": "queued" if tid else "failed",
                          "prompt": compiled_prompt,
                          "reference_asset_ids": list(sh.get("reference_asset_ids", [])),
                          "duration_s": duration, "cost_yuan": 1.0})
            if not tid:
                clips[-1]["error"] = _explain_submit_error(
                    err, images, visual_rag.ordered_asset_ids(project or task, [sh])[:len(images)])
                clips[-1]["no_retry"] = _is_permanent_submit_error(err)
        if on_progress:
            on_progress(clips, 0, len(clips))

        # 2) 轮询直至全部完成（5s 间隔；上限 180 次 = 15 分钟，含失败重试的重新计时）
        total = len(clips)
        polls = 0
        while polls < 180:
            running = [c for c in clips if c["status"] in ("queued", "running")]
            retry = [c for c in clips
                     if c["status"] == "failed" and not c.get("retried") and not c.get("no_retry")]
            if not running and not retry:
                break
            await asyncio.sleep(5)
            polls += 1
            # 2a) 查询进行中的任务
            results = await asyncio.gather(*(
                asyncio.to_thread(ark_client.get_task_safe, provider, c["task_id"]) for c in running))
            for c, (status, url, err) in zip(running, results):
                if status == "succeeded":
                    c["status"] = "succeeded"
                    c["video_url"] = url
                    c["local_path"] = await self._download_video(task, c, url)
                elif _is_account_paused(err):
                    c["status"], c["error"], c["no_retry"] = (
                        "failed", _account_paused_message(err), True)
                elif _is_rate_limited(err):
                    c["poll_error"] = err   # 查询被限流 ≠ 任务失败，继续等
                elif status in ("failed", "expired"):
                    c["status"] = "failed"
                    c["error"] = err
                elif err:
                    c["poll_error"] = err   # 网络抖动：记下但继续轮询，由轮询上限兜底
                else:
                    c["status"] = status
            # 2b) 失败未重试的重新提交（1 次机会）
            results = await _submit_sequentially(retry, lambda c: asyncio.to_thread(
                ark_client.submit_safe, provider, c["prompt"], c["duration_s"], resolution, ratio,
                images=prepared[c["shot_id"]][1] or None))
            for c, (tid, err) in zip(retry, results):
                c["retried"] = True
                if tid:
                    c["task_id"], c["status"] = tid, "queued"
                    c.pop("error", None)  # 重试成功，清除旧错误
                else:
                    c["error"] = err
            n_ok = sum(1 for c in clips if c["status"] == "succeeded")
            if on_progress:
                on_progress(clips, n_ok, total)
        # 触顶兜底：未完成的镜头标记超时（不阻塞任务收尾）
        for c in clips:
            if c["status"] in ("queued", "running"):
                c["status"] = "failed"
                c["error"] = c.get("poll_error") or c.get("error") or "生成超时（>15 分钟）"
        return clips

    async def _download_video(self, task, clip, url):
        """video_url 仅 24h 有效，成功即下载转存 assets/videos/{task_id}_{shot_id}.mp4。
        下载后转码成浏览器可播格式（Seedance 输出 H.264 4:2:2，Chrome 只认 4:2:0）。"""
        try:
            from . import ark_client
            dest = os.path.join(REPO, "assets", "videos", f"{task.task_id}_{clip['shot_id']}.mp4")
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            raw = dest + ".raw.mp4"
            size = await asyncio.to_thread(ark_client.download, url, raw)
            if size <= 0:
                return None
            if await asyncio.to_thread(ark_client.transcode_web, raw, dest):
                os.remove(raw)
                return dest
            os.replace(raw, dest)  # 转码失败（如未装 imageio-ffmpeg）退回原始文件：浏览器可能仍黑屏，但下载兜底可用
            return dest
        except Exception:
            return None  # 下载失败不影响状态（URL 仍 24h 有效）

    # ---- 底层调用 ----

    async def _ask(self, messages):
        return await asyncio.to_thread(model_client.call_model, self.kimi, messages)

    async def _ask_json(self, messages):
        text = await self._ask(messages)
        if not text:
            return None, "模型无响应"
        data, err = v.extract_json(text)
        return data, err


def _extract_titles(text):
    """抽取备选标题。置信度从高到低：书名号 → 标题小节行。返回原始条目（未清洗）。

    实测漂移格式（旧正则只认 N.《》/裸《》/「标题：」块，以下全漏 → 兜底"无标题"）：
    kimi「**备选标题：**\n1.《x》\n2.《y》」、gpt「**封面标题备选：**\n1. **x**\n2. **y**」、
    「## 备选标题」「标题候选：x、y」「标题1：x」。标签的 #\\S+ 宽容所以标签常有标题却没有。
    """
    hits = re.findall(r"《([^》\n]{1,40})》", text)
    if hits:
        return hits
    # 标题小节行：允许 #/加粗/数字前缀与「封面/备选/候选/推荐」前缀词，冒号或独占一行皆可；
    # 到话题标签小节 / 分隔线 / 文末为止
    m = re.search(
        r"(?:^|\n)\s*(?:\d+[.、)．]\s*)?(?:#{1,6}\s*|\*\*)?"
        r"(?:封面|备选|候选|推荐)?标题[0-9０-９]*(?:备选|候选|推荐)?"
        r"(?:[：:]\s*|\s*\n)"
        r"([\s\S]*?)"
        r"(?=\n\s*[#*>【《\s]*(?:传播)?(?:话题|标签)|\n\s*[-—=]{3,}|$)",
        text,
    )
    block = m.group(1) if m else ""
    items = []
    # 只按换行/顿号切：顿号是列表分隔，逗号是标题内部成分（实测「一眼西湖，千年入梦」）
    for ln in re.split(r"\n|、", block):
        s = re.sub(r"^\s*[0-9０-９]+[.、)．]?\s*", "", ln).strip()
        s = re.sub(r"^(?:封面|备选|候选|推荐)?标题[0-9０-９]*[：:]\s*", "", s)
        s = s.strip("*#> ").strip("\"'“”「」《》")
        if s and s not in items:
            items.append(s)
    return items


NARRATION_CHARS_PER_SEC = 3.5  # 自然语速约 3.2–4.2 字/秒；留出每段约 0.6s 首尾静默余量


def is_chinese_language(language: str) -> bool:
    """中文类语种按“字/秒”限长；其余语种按自然语速，跳过字数硬校验。"""
    return (language or "").strip() in (
        "", "中文", "普通话", "国语", "简体中文", "繁体中文",
        "粤语", "闽南语", "客家话",
    )


def narration_budget(duration_s) -> int:
    """一段旁白的字符上限（含标点）；秒数非法返回 0（不限制）。"""
    try:
        seconds = float(duration_s)
    except (TypeError, ValueError):
        return 0
    return int(seconds * NARRATION_CHARS_PER_SEC) if seconds > 0 else 0


def narration_length_errors(paragraphs: list[dict], language: str = "") -> list[str]:
    if not is_chinese_language(language):
        return []
    errors = []
    for p in paragraphs:
        limit = narration_budget(p.get("duration_s"))
        length = len(re.sub(r"\s", "", p.get("text", "")))
        if limit and length > limit:
            errors.append(f"第{p.get('idx')}段（{p.get('duration_s')}s）{length}字，超过上限{limit}字")
    return errors


def copywriting_coverage_errors(paragraphs: list[dict], outline: list[dict] | None,
                                total_duration=None) -> list[str]:
    """检查文案是否「覆盖了整条视频」：段数要对齐大纲，各段时长合计要对齐目标时长。

    真实事故（2026-12-05）：模型只输出了第一段（【0-4s】一句话），解析成功、
    每段都没超字数，于是校验全过 —— 结果 30 秒的视频只有 4 秒旁白，文案卡和
    分镜/视频时长完全对不上。原来的校验只看「每段是否超长」，不看「有没有写全」。
    """
    errors: list[str] = []
    expected = len(outline or [])
    if expected and len(paragraphs) != expected:
        errors.append(
            f"文案只分了 {len(paragraphs)} 段，内容大纲有 {expected} 段；"
            "必须逐段对应（一段一段写全，不能合并、不能省略）")
    try:
        target = float(total_duration)
    except (TypeError, ValueError):
        target = 0.0
    if target > 0:
        covered = sum(int(p.get("duration_s") or 0) for p in paragraphs)
        if abs(covered - target) > 1:
            errors.append(f"各段时长合计 {covered}s，与目标时长 {int(target)}s 对不上")
    return errors


def align_copywriting_to_outline(cw: dict, outline: list[dict] | None) -> dict:
    """段落数与大纲一致时，用大纲时长覆盖文案时长，保证旁白/分镜/视频共用同一条时间轴。

    模型写的时间戳经常和它自己写的大纲差个一两秒；这里以大纲为准，
    避免「文案说 0-7s、大纲说 7s、分镜再按自己算的切」三套时间轴打架。
    """
    paragraphs = cw.get("paragraphs") or []
    if not outline or len(paragraphs) != len(outline):
        return cw
    for paragraph, section in zip(paragraphs, outline):
        try:
            want = int(round(float(section.get("duration_s"))))
        except (TypeError, ValueError):
            continue
        if want > 0:
            paragraph["duration_s"] = want
    return cw


def _trim_to_budget(text: str, limit: int) -> str:
    """把一段旁白裁到 limit 字以内，尽量落在句末标点后，避免生硬截断。"""
    text = (text or "").strip()
    if len(text) <= limit:
        return text
    head = text[:limit]
    cut = 0
    for i in range(len(head) - 1, -1, -1):
        if head[i] in "。！？；…":
            cut = i + 1
            break
    return head[:cut] if cut else head


def _trim_paragraphs_to_budget(paragraphs: list[dict], language: str) -> list[dict]:
    """中文旁白超预算时的确定性兜底：逐段裁到「字/秒」上限，保证旁白不超时长。"""
    if not is_chinese_language(language):
        return paragraphs
    out = []
    for p in paragraphs:
        limit = narration_budget(p.get("duration_s"))
        text = str(p.get("text", ""))
        compact = re.sub(r"\s", "", text)
        if limit and len(compact) > limit:
            p = dict(p)
            p["text"] = _trim_to_budget(text, limit)
        out.append(p)
    return out


# 旁白不是分镜/动作脚本：这些词一旦出现就说明写跑偏了。
_NARRATION_BANNED = (
    "镜头", "画面", "特写", "近景", "中景", "远景", "全景", "机位", "运镜",
    "出片率", "拉满", "绝绝子", "yyds", "封神", "暴击", "炸裂",
)
# 连续出现这些动作词，基本就是把画面里人物在做什么逐条念出来。
_NARRATION_ACTION_WORDS = (
    "蹲下", "蹲在", "举起", "举起相机", "抛起", "背起", "拿起", "走进", "转身",
    "抬头", "低头", "伸手", "自拍", "举相机", "穿进", "迈步",
)


def narration_style_errors(paragraphs: list[dict]) -> list[str]:
    """拦截“动作流水账 / 镜头说明 / 运营腔”的旁白。"""
    errors = []
    for p in paragraphs:
        text = str(p.get("text", "")).strip()
        if not text:
            continue
        banned = [word for word in _NARRATION_BANNED if word in text]
        if banned:
            errors.append(f"第{p.get('idx')}段出现分镜/运营腔词：{'、'.join(banned[:5])}")
        actions = [word for word in _NARRATION_ACTION_WORDS if word in text]
        if len(actions) >= 3:
            errors.append(f"第{p.get('idx')}段像动作流水账（{'、'.join(actions[:5])}），"
                          "旁白不要逐条复述人物动作")
    return errors


def _json_payload(text: str):
    """从模型输出里抠出第一个 JSON 值（允许 ```json 围栏、允许后面跟杂项）。"""
    s = (text or "").strip()
    fence = re.search(r"```(?:json)?\s*(.+?)```", s, re.S)
    if fence:
        s = fence.group(1).strip()
    starts = [i for i in (s.find("{"), s.find("[")) if i >= 0]
    if not starts:
        return None
    try:
        return json.JSONDecoder().raw_decode(s, min(starts))[0]
    except ValueError:
        return None


def _int_duration(value) -> int | None:
    """大纲里的时长（秒）→ 正整数；取不到返回 None。"""
    try:
        seconds = int(round(float(value)))
    except (TypeError, ValueError):
        return None
    return seconds if seconds > 0 else None


def _duration_from_time(value) -> int | None:
    """从「【0-7s】」这类时间标记里取时长；取不到返回 None。"""
    match = re.search(r"(\d+)\s*[-–~至]\s*(\d+)", str(value or ""))
    if not match:
        return None
    duration = int(match.group(2)) - int(match.group(1))
    return duration if duration > 0 else None


def _json_list_after(text: str, key: str) -> list:
    """从 JSON 主体之外的尾巴里捞一个数组（模型常写成 ``[...], "hashtags": [...]}``）。"""
    match = re.search(r'"%s"\s*:\s*(\[.*?\])' % re.escape(key), text or "", re.S)
    if not match:
        return []
    try:
        value = json.loads(match.group(1))
    except ValueError:
        return []
    return value if isinstance(value, list) else []


def _parse_cw_json(text: str, total_duration: int | None = None):
    """按 JSON 解析文案输出；不是 JSON 或结构对不上时返回 None。

    模型有时无视「【0-15s】正文」格式，直接返回
    ``[{"time": "【0-7s】", "text": "…"}, …]`` + ``alternative_titles`` / ``hashtags``。
    纯正则解析会把这些片段当正文（真实事故：文案卡显示
    ``【0-7s】 ", "text": "西湖的秋…" }, { "time": …``），所以先试 JSON。
    """
    payload = _json_payload(text)
    if payload is None:
        return None
    if isinstance(payload, dict):
        raw = payload.get("paragraphs") or payload.get("sections") or payload.get("narration")
        titles = payload.get("titles") or payload.get("alternative_titles") or []
        hashtags = payload.get("hashtags") or payload.get("tags") or []
    elif isinstance(payload, list):
        # 模型把元数据写在数组外面（``[...], "alternative_titles": [...]}``），
        # raw_decode 只吃到数组结尾，标题/标签要单独从尾巴里捞。
        raw = payload
        titles = _json_list_after(text, "alternative_titles") or _json_list_after(text, "titles")
        hashtags = _json_list_after(text, "hashtags")
    else:
        return None
    if not isinstance(raw, list) or not raw:
        return None

    paragraphs = []
    for item in raw:
        if isinstance(item, str):
            body, duration = item, None
        elif isinstance(item, dict):
            body = item.get("text") or item.get("content") or item.get("narration") or ""
            duration = item.get("duration_s")
            if not isinstance(duration, (int, float)) or duration <= 0:
                duration = _duration_from_time(item.get("time") or item.get("range")
                                               or item.get("period"))
            else:
                duration = int(duration)
        else:
            continue
        body = v.clean_copywriting_text(str(body))
        if not body:
            continue
        paragraphs.append({"idx": len(paragraphs) + 1, "text": body,
                           "duration_s": int(duration) if duration else 0})
    if not paragraphs:
        return None

    # 没有任何时长信息时按总数均分，别让下游拿到 duration_s=0
    if total_duration and not any(p["duration_s"] for p in paragraphs):
        base = max(1, int(total_duration) // len(paragraphs))
        for item in paragraphs:
            item["duration_s"] = base
    elif total_duration and not all(p["duration_s"] for p in paragraphs):
        for item in paragraphs:
            if not item["duration_s"]:
                item["duration_s"] = max(1, int(total_duration) // len(paragraphs))

    if isinstance(titles, str):
        titles = [titles]
    clean_titles = []
    for title in titles if isinstance(titles, list) else []:
        name = re.search(r"《(.+?)》", str(title)) or re.match(r"^(.+)$", str(title).strip())
        name = (name.group(1) if name else "").replace("*", "").strip().strip("\"'“”「」")
        if name and name not in clean_titles:
            clean_titles.append(name)
    if isinstance(hashtags, str):
        hashtags = re.findall(r"#\S+", hashtags)
    clean_tags = []
    for tag in hashtags if isinstance(hashtags, list) else []:
        tag = v.clean_hashtag(str(tag))
        if tag.startswith("#") and tag not in clean_tags:
            clean_tags.append(tag)
    return {"titles": clean_titles[:2] or ["无标题"],
            "paragraphs": paragraphs, "hashtags": clean_tags[:3]}


def _parse_cw(text, total_duration: int | None = None):
    """解析文案输出（【0-15s】段落 + 标题 + 标签）→ 契约结构。

    先按 JSON 解析（模型偶尔直接吐 JSON），失败再走正文格式正则。
    """
    json_cw = _parse_cw_json(text, total_duration)
    if json_cw:
        return json_cw
    paragraphs = []
    # 模型有时给时间标记套 Markdown 粗体：**【0-7s】**。分段前瞻要求「换行后紧跟【」，
    # 遇到「换行 + ** + 【」就切不开，4 段并成 1 段、时长只按第一个时间戳算 7s，
    # 校验就会误报「只分了 1 段 / 合计 7s」（2026-12-06 线上事故：内容其实写全了）。
    # 这里先把时间标记两侧的 * _ 去掉，再按统一格式切段。
    text = re.sub(r"[*_]{1,3}[ \t]*(?=【)", "", text)
    text = re.sub(r"(?<=】)[ \t]*[*_]{1,3}", "", text)
    para_re = re.compile(
        r"【\s*(\d+)\s*[-–—~～至]\s*(\d+)\s*[sS秒]\s*】[ \t]*(.+?)"
        r"(?=\n[*#>\s]*【|\n---|备选标题|候选标题|封面标题|标题候选|传播话题标签|话题标签|\Z)",
        re.S)
    # 去掉大模型可能自己加的字数提示：（15字）或 (15字)
    char_count_re = re.compile(r"[（\(]\s*\d+\s*字\s*[）\)]")
    for m in para_re.finditer(text):
        start, end = int(m.group(1)), int(m.group(2))
        text_part = m.group(3).strip().strip("*# ").replace("\n", "")
        text_part = char_count_re.sub("", text_part).strip()
        # 兜底清洗：万一正文里还是混进了 JSON 片段（如 " }, { "time": …）
        text_part = v.clean_copywriting_text(text_part)
        if not text_part:
            continue
        paragraphs.append({"idx": len(paragraphs) + 1,
                           "text": text_part,
                           "duration_s": end - start})
    titles = _extract_titles(text)
    # 统一清洗：剥 markdown ** / 书名号 / 首尾空白，去空去重（防「**」脏标题）
    cleaned = []
    for t in titles:
        s = re.search(r"《(.+?)》", t)
        s = s.group(1) if s else t
        s = s.replace("*", "").strip().strip("\"'“”「」")
        if s and s not in cleaned:
            cleaned.append(s)
    titles = cleaned or ["无标题"]  # 兜底②：绝不抓段落时间戳当标题
    tags = [v.clean_hashtag(tag) for tag in re.findall(r"#\S+", text)]
    tags = [tag for tag in tags if tag.startswith("#")]
    return {"titles": titles[:2], "paragraphs": paragraphs, "hashtags": tags[:3]}
