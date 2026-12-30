# -*- coding: utf-8 -*-

import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from fastapi import HTTPException


BACKEND = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if BACKEND not in sys.path:
    sys.path.insert(0, BACKEND)

from app.domain import project as P  # noqa: E402
from app.services import workflow  # noqa: E402
from app.api.routes import storyboard as storyboard_api  # noqa: E402
from app.api.routes import generation as generation_api  # noqa: E402
from app.pipeline import ark_client, composer, media_catalog, segment_planner, validate, visual_rag  # noqa: E402
from app.pipeline.pipeline import (PipelineRunner, narration_budget,  # noqa: E402
                                   narration_length_errors)
from app.schemas import GenerateSegmentsRequest, ShotPatch  # noqa: E402


REQUEST = {
    "city": "杭州",
    "location": "西湖北山街",
    "scene_type": "景区推荐",
    "theme": "夜游北山街",
    "audience": "年轻游客",
    "style": "写实",
    "duration_s": 30,
    "aspect_ratio": "9:16",
    "resolution": "720p",
    "video_model": "seedance-2.0-pro",
    "description": "",
    "assets": [],
}


ANALYSIS = {
    "summary": "湖边道路",
    "visible_elements": ["道路、湖面、山体"],
    "spatial_layout": ["道路在湖面前方"],
    "architecture_and_materials": ["沥青道路"],
    "viewpoint": {"camera_position": "地面", "angle": "平视", "shot_size": "中景"},
    "lighting_weather_season": {"time_of_day": "夜晚"},
    "must_keep_candidates": ["道路与湖面的空间关系"],
    "allowed_changes": ["少量行人"],
    "suitable_shots": ["道路平移"],
    "unsupported_or_risky_shots": ["大范围航拍"],
    "visible_text": [],
    "uncertain": ["山体名称"],
}


def _shots(durations):
    return [{
        "shot_id": index,
        "duration_s": duration,
        "prompt": f"镜头{index}",
        "narration": f"第{index}句。",
        "reference_asset_ids": [f"ref_{index:03d}"],
    } for index, duration in enumerate(durations, 1)]


class SegmentPlannerTests(unittest.TestCase):
    def test_shot_budget_uses_only_needed_images(self):
        self.assertEqual(validate.shot_count_range(20, 5), (3, 3))
        self.assertEqual(validate.shot_count_range(20, 1), (1, 1))

    def test_ark_continuation_sends_video_reference(self):
        with patch.object(ark_client, "_post", return_value={"id": "task-1"}) as submit:
            task_id, error = ark_client.submit(
                {"model": "seedance-test"}, "向后延长视频1", 5, images=["data:image/png;base64,a"],
                video="https://example/previous.mp4", audio="data:audio/wav;base64,a",
                generate_audio=True)
        self.assertEqual((task_id, error), ("task-1", None))
        body = submit.call_args.args[2]
        self.assertEqual([item.get("role") for item in body["content"][1:]],
                         ["reference_image", "reference_video", "reference_audio"])

    def test_each_reference_gets_one_shot_and_one_request(self):
        storyboard = segment_planner.attach_segment_plan({"scenes": [{"shot_list": _shots([4, 6, 6, 4])}]})
        self.assertEqual([row["shot_ids"] for row in storyboard["segments"]], [[1], [2], [3], [4]])
        self.assertEqual([row["duration_ms"] for row in storyboard["segments"]], [4_000, 6_000, 6_000, 4_000])
        self.assertEqual(segment_planner.validate_segment_plan(storyboard, 20_000), [])

    def test_one_image_twenty_seconds_is_one_shot_with_continuation(self):
        storyboard = segment_planner.attach_segment_plan({"scenes": [{"shot_list": _shots([20])}]})
        self.assertEqual([row["shot_ids"] for row in storyboard["segments"]], [[1], [1]])
        self.assertEqual([row["duration_ms"] for row in storyboard["segments"]], [15_000, 5_000])
        self.assertEqual(storyboard["segments"][1]["previous_segment_id"], "seg_01")
        self.assertEqual(segment_planner.validate_segment_plan(storyboard, 20_000), [])
        project = P.Project("p_prompt_continuation", {**REQUEST, "duration_s": 20}, username="tester")
        project.storyboard = storyboard
        prompt, _ = visual_rag.compile_segment_input(project, storyboard["segments"][1])
        self.assertIn("完整的5秒", prompt)
        self.assertIn("Shot 1（0–5秒", prompt)
        self.assertIn("沿用视频1", prompt)

    def test_reusing_reference_is_allowed(self):
        """同一张参考图可以被多个 Shot 复用（不同镜头展现同一张照片的不同特点）。"""
        shots = _shots([4, 6, 6, 4])
        shots[-1]["reference_asset_ids"] = shots[0]["reference_asset_ids"]
        storyboard = segment_planner.attach_segment_plan({"scenes": [{"shot_list": shots}]})
        self.assertEqual(storyboard["segments"][-1]["reference_asset_ids"],
                         storyboard["segments"][0]["reference_asset_ids"])
        self.assertEqual(segment_planner.validate_segment_plan(storyboard, 20_000), [])

    def test_seedance_prompt_is_dynamic_and_forbids_bgm(self):
        project = P.Project("p_prompt", {**REQUEST, "duration_s": 12}, username="tester")
        project.storyboard = segment_planner.attach_segment_plan({"scenes": [{"shot_list": _shots([4, 4, 4])}]})
        prompt, images = visual_rag.compile_segment_input(project, project.storyboard["segments"][0])
        self.assertFalse(images)
        self.assertIn("完整的4秒", prompt)
        self.assertIn("@音频1只用于参考唯一画外旁白", prompt)
        self.assertIn("不得增字、删字、换词", prompt)
        self.assertIn("绝对禁止生成任何背景音乐", prompt)
        self.assertIn("Shot 1（0–4秒", prompt)
        self.assertNotIn("Shot 2（", prompt)
        self.assertIn("不要跳切", prompt)


class VisualFlowTests(unittest.IsolatedAsyncioTestCase):
    def test_kimi_guidance_is_independent_of_local_music(self):
        project = P.Project("p_music_guidance", dict(REQUEST), username="tester")
        project.copywriting = {"paragraphs": [{"duration_s": 4, "text": "沿湖慢行"}]}
        response = ('{"style":"氛围电子","tempo":"80-95 BPM，轻缓脉冲",'
                    '"instruments":"柔和合成器与钢琴","mood":"夜色中渐渐开阔",'
                    '"reason":"旁白短句留有空间","search_keywords":["ambient travel"],'
                    '"example_tracks":[]}')
        with patch.object(media_catalog, "bgm_catalog", side_effect=AssertionError("不应读取曲库")), \
                patch.object(media_catalog.model_client, "call_model", return_value=response) as call:
            guidance = media_catalog.recommend_bgm(project, provider={"api_key": "test"})
        self.assertEqual(guidance["style"], "氛围电子")
        self.assertIn("沿湖慢行", call.call_args.args[1][1]["content"])
        self.assertNotIn("候选 BGM", call.call_args.args[1][1]["content"])

    def test_music_guidance_distinguishes_call_failure_from_invalid_json(self):
        project = P.Project("p_music_failure", dict(REQUEST), username="tester")
        provider = {"api_key": "test", "temperature": 1}
        cases = [(None, "未返回有效回复"), ("", "未返回有效回复"),
                 ("not json", "格式无效")]
        for response, error in cases:
            with self.subTest(response=response), \
                    patch.object(media_catalog.model_client, "call_model", return_value=response), \
                    self.assertRaisesRegex(RuntimeError, error):
                media_catalog.recommend_bgm(project, provider=provider)
        with patch.object(media_catalog.model_client, "call_model",
                          side_effect=media_catalog.model_client.ModelCallError("模型接口调用失败（HTTP 400）")), \
                self.assertRaisesRegex(RuntimeError, "HTTP 400"):
            media_catalog.recommend_bgm(project, provider=provider)

    def _segment_project(self):
        project = P.Project("p_test_segments", dict(REQUEST), username="tester")
        project.status = "waiting_storyboard_confirm"
        project.voice = {
            "status": "selected", "version": 1, "voice_id": "voice_test",
            "name": "测试音色", "reference_sha256": "voice-v1", "reference_path": "unused.wav",
        }
        project.music = {"status": "explicit_none", "version": 1, "selected": None}
        project.storyboard = segment_planner.attach_segment_plan({"scenes": [{"shot_list": _shots([6, 9, 7, 8])}]})
        return project

    def test_project_persists_private_media_paths_but_hides_them_from_api(self):
        project = self._segment_project()
        project.voice["reference_path"] = r"D:\private\voice.wav"
        project.music = {"status": "selected", "version": 2, "selected": {
            "bgm_id": "bgm_01", "title": "Test", "local_path": r"D:\private\bgm.mp3",
        }}
        with tempfile.TemporaryDirectory() as folder, patch.object(P, "PROJECTS_DIR", folder):
            project.dump()
            P.PROJECTS.pop(project.project_id, None)
            loaded = P.load_project(project.project_id)
            self.assertEqual(loaded.voice["reference_path"], r"D:\private\voice.wav")
            self.assertEqual(loaded.music["selected"]["local_path"], r"D:\private\bgm.mp3")
            public = loaded.to_dict()
            self.assertNotIn("reference_path", public["voice"])
            self.assertNotIn("local_path", public["music"]["selected"])
            P.PROJECTS.pop(project.project_id, None)

    def test_voice_version_change_marks_completed_segment_stale(self):
        project = self._segment_project()
        task = P.SegmentTask("st_voice_version", project.project_id, "batch", {
            "segments": ["seg_01"], "voice_reference_sha256": "voice-v1", "voice_version": 1,
        })
        task.init_segments([project.storyboard["segments"][0]])
        task.segments[0].update({"status": "completed", "video_url": "/assets/test.mp4"})
        task.status = "completed"
        project.segment_tasks.append(task.task_id)
        P.SEGMENT_TASKS[task.task_id] = task
        try:
            self.assertEqual(P.merge_segment_results(project)["seg_01"]["status"], "completed")
            project.voice = {"status": "selected", "version": 2, "reference_sha256": "voice-v2"}
            self.assertEqual(P.merge_segment_results(project)["seg_01"]["status"], "stale")
        finally:
            P.SEGMENT_TASKS.pop(task.task_id, None)

    async def test_editing_shot_invalidates_only_owning_segment(self):
        project = self._segment_project()
        project.status = "video_ready"
        project.render = {"status": "completed", "version": 1}
        project.final_video = {"status": "completed", "url": "/assets/final.mp4"}
        P.PROJECTS[project.project_id] = project
        try:
            with tempfile.TemporaryDirectory() as folder, patch.object(P, "PROJECTS_DIR", folder):
                response = await storyboard_api.update_shot(
                    project.project_id, 1, ShotPatch(prompt="修改后的镜头一"), user="tester")
            self.assertEqual(response["invalidated_segment_id"], "seg_01")
            self.assertEqual(project.storyboard["segments"][0]["status"], "stale")
            self.assertEqual(project.storyboard["segments"][1]["status"], "pending")
            self.assertEqual(project.final_video["status"], "none")
        finally:
            P.PROJECTS.pop(project.project_id, None)

    async def test_editing_duration_rebuilds_all_segment_boundaries(self):
        project = self._segment_project()
        P.PROJECTS[project.project_id] = project
        try:
            with tempfile.TemporaryDirectory() as folder, patch.object(P, "PROJECTS_DIR", folder):
                response = await storyboard_api.update_shot(
                    project.project_id, 1, ShotPatch(duration_s=5), user="tester")
            self.assertEqual([row["duration_ms"] for row in project.storyboard["segments"]],
                             [5_000, 9_000, 7_000, 8_000])
            self.assertEqual(response["invalidated_segment_ids"],
                             ["seg_01", "seg_02", "seg_03", "seg_04"])
            self.assertEqual(project.request["duration_s"], 29)
        finally:
            P.PROJECTS.pop(project.project_id, None)

    async def test_infeasible_duration_edit_is_atomic(self):
        project = P.Project("p_atomic_duration", dict(REQUEST), username="tester")
        project.status = "waiting_storyboard_confirm"
        project.storyboard = segment_planner.attach_segment_plan(
            {"scenes": [{"shot_list": _shots([15, 15])}]})
        P.PROJECTS[project.project_id] = project
        try:
            with self.assertRaises(HTTPException) as error:
                await storyboard_api.update_shot(
                    project.project_id, 2, ShotPatch(duration_s=1), user="tester")
            self.assertEqual(error.exception.status_code, 400)
            self.assertEqual(project.storyboard["scenes"][0]["shot_list"][1]["duration_s"], 15)
            self.assertEqual(project.request["duration_s"], 30)
        finally:
            P.PROJECTS.pop(project.project_id, None)

    async def test_generation_requires_voice_and_explicit_music_choice(self):
        project = self._segment_project()
        project.voice = {"status": "none", "version": 0}
        P.PROJECTS[project.project_id] = project
        try:
            with self.assertRaises(HTTPException) as error:
                await generation_api.generate_batch(project.project_id, GenerateSegmentsRequest(), user="tester")
            self.assertEqual(error.exception.detail["code"], "voice_required")
            project.voice = {"status": "selected", "version": 1, "reference_sha256": "voice-v1"}
            project.music = {"status": "waiting_select", "version": 0}
            with self.assertRaises(HTTPException) as error:
                await generation_api.generate_batch(project.project_id, GenerateSegmentsRequest(), user="tester")
            self.assertEqual(error.exception.detail["code"], "music_required")
        finally:
            P.PROJECTS.pop(project.project_id, None)

    async def test_selected_segment_creates_one_segment_task(self):
        project = self._segment_project()
        P.PROJECTS[project.project_id] = project
        scheduled = []

        def capture_task(coro):
            scheduled.append(coro)
            return None

        try:
            with tempfile.TemporaryDirectory() as folder, patch.object(P, "PROJECTS_DIR", folder), \
                    patch.object(P, "SEGMENT_TASKS_DIR", folder), \
                    patch.object(workflow.asyncio, "create_task", side_effect=capture_task):
                response = await generation_api.generate_batch(
                    project.project_id, GenerateSegmentsRequest(segments=["seg_01"]), user="tester")
            task = P.SEGMENT_TASKS[response["task_id"]]
            self.assertEqual(task.request["segments"], ["seg_01"])
            self.assertEqual(task.segments[0]["shot_ids"], [1])
            self.assertEqual(P.active_segment_ids(project), {"seg_01"})
        finally:
            for coro in scheduled:
                coro.close()
            for task_id in project.segment_tasks:
                P.SEGMENT_TASKS.pop(task_id, None)
            P.PROJECTS.pop(project.project_id, None)

    async def test_one_image_shot_selects_both_continuation_calls(self):
        project = P.Project("p_one_image", {**REQUEST, "duration_s": 20}, username="tester")
        project.status = "waiting_storyboard_confirm"
        project.voice = {"status": "selected", "version": 1, "reference_sha256": "voice-v1"}
        project.music = {"status": "explicit_none", "version": 1, "selected": None}
        project.storyboard = segment_planner.attach_segment_plan(
            {"scenes": [{"shot_list": _shots([20])}]})
        P.PROJECTS[project.project_id] = project
        scheduled = []
        try:
            with tempfile.TemporaryDirectory() as folder, patch.object(P, "PROJECTS_DIR", folder), \
                    patch.object(P, "SEGMENT_TASKS_DIR", folder), \
                    patch.object(workflow.asyncio, "create_task", side_effect=lambda coro: scheduled.append(coro)):
                response = await generation_api.generate_batch(
                    project.project_id, GenerateSegmentsRequest(shot_ids=[1]), user="tester")
            task = P.SEGMENT_TASKS[response["task_id"]]
            self.assertEqual(task.request["segments"], ["seg_01", "seg_02"])
            self.assertEqual([item["shot_ids"] for item in task.segments], [[1], [1]])
        finally:
            for coro in scheduled:
                coro.close()
            for task_id in project.segment_tasks:
                P.SEGMENT_TASKS.pop(task_id, None)
            P.PROJECTS.pop(project.project_id, None)

    async def test_second_part_uses_first_video_as_continuation_input(self):
        project = P.Project("p_continue", {**REQUEST, "duration_s": 20}, username="tester")
        project.storyboard = segment_planner.attach_segment_plan(
            {"scenes": [{"shot_list": _shots([20])}]})
        runner = PipelineRunner()
        runner.seedance = {"model": "test", "resolution": "720p"}
        # 用假的 2.0 provider 跑这段；把 2.5 置空，避免本地 config.json 里配了 2.5 时被优先选中
        runner.seedance_25 = None
        with tempfile.TemporaryDirectory() as folder:
            image_path = Path(folder) / "ref.png"
            image_path.write_bytes(b"image")
            voice_path = Path(folder) / "voice.wav"
            voice_path.write_bytes(b"audio")
            project.reference_assets = [{"asset_id": "ref_001", "local_path": str(image_path)}]
            project.voice = {"reference_path": str(voice_path), "reference_sha256": "voice-v1", "version": 1}
            with patch("app.pipeline.ark_client.submit", side_effect=[("task-1", None), ("task-2", None)]) as submit, \
                    patch("app.pipeline.ark_client.get_task", side_effect=[("succeeded", "https://example/first.mp4", None),
                                                                           ("succeeded", "https://example/next.mp4", None)]), \
                    patch.object(runner, "_download_segment", new=AsyncMock(return_value={"normalized_av_path": "saved.mp4"})), \
                    patch("app.pipeline.pipeline.asyncio.sleep", new=AsyncMock()):
                clips = await runner._run_continuation_jobs(
                    project, project.storyboard["segments"], SimpleNamespace(task_id="test"),
                    None, "9:16", "720p")
            self.assertEqual([clip["status"] for clip in clips], ["succeeded", "succeeded"])
            self.assertIsNone(submit.call_args_list[0].kwargs["video"])
            self.assertEqual(submit.call_args_list[1].kwargs["video"], "https://example/first.mp4")
            self.assertIsNone(submit.call_args_list[1].kwargs["images"])

    async def test_failed_replan_preserves_existing_video_and_storyboard(self):
        project = self._segment_project()
        project.status = "storyboarding"
        project.final_video = {"status": "completed", "url": "/assets/old.mp4"}
        old_board = project.storyboard
        with tempfile.TemporaryDirectory() as folder, patch.object(P, "PROJECTS_DIR", folder), \
                patch.object(workflow.runner, "generate_storyboard", new=AsyncMock(side_effect=RuntimeError("模型失败"))):
            await workflow._run_storyboard(project, replan=True)
        self.assertEqual(project.status, "completed")
        self.assertEqual(project.final_video["url"], "/assets/old.mp4")
        self.assertEqual(project.storyboard, old_board)

    async def test_successful_replan_invalidates_old_results(self):
        project = self._segment_project()
        project.status = "storyboarding"
        project.final_video = {"status": "completed", "url": "/assets/old.mp4"}
        project.segment_tasks = ["st_old"]
        project.render_tasks = ["rt_old"]

        async def new_board(target):
            target.storyboard = segment_planner.attach_segment_plan(
                {"scenes": [{"shot_list": _shots([15, 15])}]})

        with tempfile.TemporaryDirectory() as folder, patch.object(P, "PROJECTS_DIR", folder), \
                patch.object(workflow.runner, "generate_storyboard", new=new_board), \
                patch.object(workflow.visual_rag, "public_visual_assets", return_value={}), \
                patch.object(workflow.kb, "visual_assets", return_value={}):
            await workflow._run_storyboard(project, replan=True)
        self.assertEqual(project.status, "waiting_storyboard_confirm")
        self.assertEqual(project.segment_tasks, [])
        self.assertEqual(project.render_tasks, [])
        self.assertEqual(project.final_video["status"], "none")

    async def test_mock_media_keeps_native_audio_and_builds_clean_video(self):
        project = P.Project("p_test_media_loop", {**REQUEST, "duration_s": 4}, username="tester")
        project.voice = {"status": "selected", "version": 1, "reference_sha256": "voice-v1"}
        project.music = {"status": "explicit_none", "version": 1, "selected": None}
        project.storyboard = segment_planner.attach_segment_plan({"scenes": [{"shot_list": _shots([4])}]})
        roots = [
            Path(P.REPO) / "assets" / "videos" / project.project_id,
            Path(composer.RENDER_ROOT) / project.project_id,
        ]
        try:
            task = P.SegmentTask("st_test_media", project.project_id, "batch", {
                "segments": ["seg_01"], "voice_reference_sha256": "voice-v1", "voice_version": 1,
            })
            runner = PipelineRunner()
            # 三个视频档位全部置空 → 走「模拟占位视频」分支（本用例只验证音轨与合成）
            runner.seedance = None
            runner.seedance_25 = None
            runner.h3 = None
            clips = await runner.generate_segments(project, ["seg_01"], task=task)
            self.assertEqual(clips[0]["status"], "succeeded")
            self.assertTrue(Path(clips[0]["native_audio_path"]).is_file())
            result = composer.compose_project(project, {"seg_01": {**clips[0], "status": "completed"}}, version=1)
            self.assertTrue(Path(result["clean"]["local_path"]).is_file())
            self.assertIsNone(result["with_bgm"])
            self.assertAlmostEqual(result["duration_s"], 4, delta=0.15)
            bgm = media_catalog.bgm_catalog()[0]
            project.music = {"status": "selected", "version": 2,
                             "selected": bgm}
            mixed = composer.compose_project(
                project, {"seg_01": {**clips[0], "status": "completed"}}, version=2)
            self.assertTrue(Path(mixed["clean"]["local_path"]).is_file())
            self.assertTrue(Path(mixed["with_bgm"]["local_path"]).is_file())
            self.assertTrue(Path(mixed["bgm_bed"]["local_path"]).is_file())
            project.final_video = mixed
            self.assertNotIn("local_path", project.to_dict()["final_video"]["bgm_bed"])
            self.assertEqual(mixed["default_variant"], "with_bgm")
            self.assertEqual(mixed["bgm_mix"]["strategy"], "loudness_normalized_mix")
            self.assertEqual(mixed["bgm_mix"]["gain_db"], 0)
            mixed_level = composer.mean_audio_level_dbfs(mixed["with_bgm"]["local_path"])
            self.assertIsNotNone(mixed_level)
            self.assertGreater(mixed_level, -30, "带 BGM 版本中的音乐响度低到不可听")
            quieter = composer.remix_render(mixed, video_gain_db=0, bgm_gain_db=-12,
                                            mix_version=1)
            quieter_level = composer.mean_audio_level_dbfs(quieter["with_bgm"]["local_path"])
            self.assertEqual(quieter["bgm_mix"]["gain_db"], -12)
            self.assertEqual(quieter["bgm_mix"]["video_gain_db"], 0)
            self.assertEqual(quieter["clean"]["local_path"], mixed["clean"]["local_path"])
            self.assertNotEqual(quieter["with_bgm"]["local_path"], mixed["with_bgm"]["local_path"])
            self.assertIsNotNone(quieter_level)
            self.assertGreater(mixed_level - quieter_level, 2,
                               "成片后调整 BGM 音量没有改变导出的音轨响度")
            silent = composer.remix_render(mixed, video_gain_db=-60, bgm_gain_db=-60,
                                           mix_version=2)
            self.assertLess(composer.mean_audio_level_dbfs(silent["with_bgm"]["local_path"]), -70)
        finally:
            for root in roots:
                if root.is_dir():
                    shutil.rmtree(root)

    async def test_search_stops_for_user_confirmation(self):
        project = P.Project("p_test_search", dict(REQUEST), username="tester")
        candidates = [{
            "candidate_id": "ref_candidate", "image_url": "https://img.example/ref.jpg",
            "source_page_url": "https://source.example/page", "title": "北山街",
            "provider": "qianfan_image_search",
        }]
        with tempfile.TemporaryDirectory() as folder, patch.object(P, "PROJECTS_DIR", folder), \
                patch.object(workflow.model_client, "load_image_search_config", return_value={"api_key": "x"}), \
                patch.object(workflow.reference_search, "search_images", return_value=candidates):
            await workflow._run_reference_search(project)
        self.assertEqual(project.status, "waiting_reference_confirm")
        self.assertEqual(project.reference_candidates[0]["candidate_id"], "ref_candidate")
        self.assertFalse(project.planning)

    async def test_analysis_builds_profile_before_copywriting(self):
        project = P.Project("p_test_analysis", dict(REQUEST), username="tester")
        selected = [{
            "candidate_id": "ref_candidate", "image_url": "https://img.example/ref.jpg",
            "source_page_url": "https://source.example/page", "title": "北山街",
            "provider": "qianfan_image_search",
        }]
        asset = {
            "asset_id": "ref_contenthash", "local_path": "unused-in-mock.png",
            "cached_url": "/assets/references/p/ref_contenthash.png", "place_name": "西湖北山街",
            "analysis_status": "pending",
        }
        observation = {"model": "vision", "analysis": ANALYSIS, "usage": {}}
        start_copywriting = AsyncMock()
        with tempfile.TemporaryDirectory() as folder, patch.object(P, "PROJECTS_DIR", folder), \
                patch.object(workflow.model_client, "load_vlm_config", return_value={"api_key": "x"}), \
                patch.object(workflow.visual_rag, "cache_candidate", return_value=asset), \
                patch.object(workflow.vlm_client, "analyze_image", return_value=observation), \
                patch.object(workflow.kb, "visual_assets", return_value={}), \
                patch.object(workflow, "_run_copywriting", new=start_copywriting):
            await workflow._run_reference_analysis(project, selected)
        self.assertEqual(project.reference_version, 1)
        self.assertEqual(project.visual_profile["reference_asset_ids"], ["ref_contenthash"])
        self.assertEqual(project.reference_assets[0]["observation"]["analysis"]["summary"], "湖边道路")
        start_copywriting.assert_awaited_once_with(project)


class NarrationBudgetTest(unittest.TestCase):
    """旁白字数上限：3.5 字/秒（含标点），超限必须被拦下重写。"""

    def test_budget_by_seconds(self):
        self.assertEqual(narration_budget(4), 14)
        self.assertEqual(narration_budget(15), 52)
        self.assertEqual(narration_budget(None), 0)

    def test_overlong_paragraph_flagged(self):
        paragraphs = [
            {"idx": 1, "duration_s": 4, "text": "荷叶比人还高，荷花正开"},                  # 11 字 → 未超预算
            {"idx": 2, "duration_s": 4, "text": "一眼望去，湖面好开阔，垂柳、山林、古塔全在框里，小船划过，风都变慢了。"},
        ]
        errors = narration_length_errors(paragraphs)
        self.assertEqual(len(errors), 1)
        self.assertIn("第2段", errors[0])

    def test_short_paragraphs_pass(self):
        self.assertEqual(narration_length_errors(
            [{"idx": 1, "duration_s": 4, "text": "冲进西湖的夏天"}]), [])


if __name__ == "__main__":
    unittest.main()
