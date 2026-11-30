# -*- coding: utf-8 -*-
"""Agent「自主回退 / 重新规划下游」链路测试（unittest，不依赖真实模型/数据库）。

事故背景：用户改完文案（下游分镜/镜头/成片全部作废）后说「再合成」。
前端 step 还停在 8，编排层又用这个过期 step 去 advance —— 只会得到
「当前阶段不可推进」；分镜为空时 edit_storyboard 也只回 404，agent 无法自主恢复。

修复：
- 阶段由 state.resolve_step 按项目真实状态解析，advance 按真实阶段分发；
- 新增 rebuild_storyboard / generate_segments / compose_video 三个下游工具；
- 改卡工具返回 invalidated / stage / next，模型知道下游被作废、下一步做什么。
"""
import os
import sys
import unittest
from unittest import mock

BACKEND = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if BACKEND not in sys.path:
    sys.path.insert(0, BACKEND)

from app.agent import conductor, state, tools_v2  # noqa: E402
from app.domain import project as P  # noqa: E402
from app.pipeline import media_catalog  # noqa: E402


class _FakeStorage:
    def __init__(self):
        self.projects = {}

    def save_project(self, data):
        self.projects[data["project_id"]] = data

    def save_task(self, data, kind):
        pass

    def projects(self, username=None):
        return list(self.projects.values())

    def get_project(self, pid):
        return self.projects.get(pid)

    def get_task(self, tid, kind):
        return None


def _make_project(status="waiting_confirm"):
    project = P.Project("p_recovery", {
        "city": "杭州", "location": "西湖", "scene_type": "景区推荐",
        "theme": "西湖宣传片", "duration_s": 15, "mode": "story",
    }, username="alice")
    project.planning = {
        "outline": [{"index": 0, "title": "初见西湖", "content": "", "duration_s": 15}],
        "shot_wishlist": [{"shot_index": 1, "subject": "西湖水面",
                           "shot_size": "大远景", "time_of_day": "清晨"}],
        "visual_style_bible": {"tone": "大气唯美", "people": "人物背影"},
    }
    project.copywriting = {"titles": ["西湖"], "hashtags": ["#西湖"],
                           "paragraphs": [{"idx": 1, "text": "一水望孤山。", "duration_s": 15}]}
    project.status = status
    return project


def _with_storyboard(project):
    project.storyboard = {
        "theme": "西湖",
        "scenes": [{"scene_id": "s1", "shot_list": [
            {"shot_id": 1, "duration_s": 15, "narration": "一水望孤山",
             "prompt": "西湖晨雾", "shot_size": "大远景", "subject": "西湖"}]}],
        "segments": [{"segment_id": "seg1", "shot_ids": [1], "status": "pending"}],
    }
    return project


def _with_completed_final(project):
    _with_storyboard(project)
    project.voice = {"status": "selected", "voice_id": "voice_01_female_fresh",
                     "name": "清新探索女声", "version": 1,
                     "reference_sha256": "sha"}
    project.render = {"status": "completed", "version": 1}
    project.final_video = {"status": "completed", "url": "/assets/final.mp4",
                           "preview_url": "", "duration_s": 15,
                           "resolution": "1080p", "aspect_ratio": "9:16"}
    project.status = "completed"
    return project


class ResolveStepTests(unittest.TestCase):
    def setUp(self):
        self._old_storage = P.STORAGE
        P.STORAGE = _FakeStorage()

    def tearDown(self):
        P.STORAGE = self._old_storage

    def test_stale_client_step_does_not_hide_real_stage(self):
        project = _make_project(status="waiting_confirm")
        self.assertEqual(state.resolve_step(project, 8), 4)

    def test_completed_and_video_ready(self):
        project = _with_completed_final(_make_project())
        self.assertEqual(state.resolve_step(project, 4), 8)
        project.final_video = {"status": "none"}
        project.render = {"status": "none"}
        project.status = "video_ready"
        self.assertEqual(state.resolve_step(project, 4), 7)


class AdvanceDispatchTests(unittest.IsolatedAsyncioTestCase):
    """advance 必须按真实阶段执行：文案被改过就要先重新拆分镜，而不是报「不可推进」。"""

    def setUp(self):
        self._old_storage = P.STORAGE
        P.STORAGE = _FakeStorage()

    def tearDown(self):
        P.STORAGE = self._old_storage

    async def _collect(self, project, step, message):
        events = []
        async for ev in tools_v2.run_advance(project, None, step, message):
            events.append(ev)
        return events

    async def test_stage4_advance_rebuilds_storyboard(self):
        project = _make_project(status="waiting_confirm")
        calls = {"copy": 0}

        async def fake_copywriting_confirm(project_, provider, text):
            calls["copy"] += 1
            _with_storyboard(project_)
            project_.status = "waiting_storyboard_confirm"
            yield {"type": "storyboard", "theme": "西湖", "shots": []}
            yield {"type": "done", "status": "awaiting_storyboard_confirm"}

        with mock.patch.object(tools_v2, "run_copywriting_confirm",
                               new=fake_copywriting_confirm):
            events = await self._collect(project, 8, "再合成")

        self.assertEqual(calls["copy"], 1)
        self.assertTrue(any(ev.get("type") == "stage" and ev.get("step") == 4
                            for ev in events))
        self.assertEqual(events[-1]["status"], "awaiting_storyboard_confirm")

    async def test_stage8_advance_recomposes_only_when_asked(self):
        project = _with_completed_final(_make_project())
        calls = {"render": 0}

        async def fake_render(project_, provider):
            calls["render"] += 1
            yield {"type": "done", "status": "completed"}

        with mock.patch.object(P, "merge_segment_results",
                               return_value={"seg1": {"status": "completed"}}), \
                mock.patch.object(tools_v2, "run_render", new=fake_render):
            events = await self._collect(project, 8, "再合成")
        self.assertEqual(calls["render"], 1)
        self.assertEqual(events[-1]["status"], "completed")

        # 只是「继续」不算明确要重新合成，不能默默再烧一次
        calls["render"] = 0
        with mock.patch.object(P, "merge_segment_results",
                               return_value={"seg1": {"status": "completed"}}), \
                mock.patch.object(tools_v2, "run_render", new=fake_render):
            events = await self._collect(project, 8, "继续")
        self.assertEqual(calls["render"], 0)
        self.assertEqual(events[-1]["status"], "awaiting_input")


class DownstreamToolsTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self._old_storage = P.STORAGE
        P.STORAGE = _FakeStorage()

    def tearDown(self):
        P.STORAGE = self._old_storage

    async def _collect(self, gen):
        return [ev async for ev in gen]

    async def test_rebuild_storyboard_emits_card(self):
        project = _make_project(status="waiting_confirm")
        calls = {"copy": 0}

        async def fake_copywriting_confirm(project_, provider, text):
            calls["copy"] += 1
            _with_storyboard(project_)
            project_.status = "waiting_storyboard_confirm"
            yield {"type": "storyboard", "theme": "西湖", "shots": []}
            yield {"type": "done", "status": "awaiting_storyboard_confirm"}

        with mock.patch.object(tools_v2, "run_copywriting_confirm",
                               new=fake_copywriting_confirm):
            events = await self._collect(tools_v2.run_rebuild_storyboard(project, None))

        self.assertEqual(calls["copy"], 1)
        self.assertIn("storyboard", [ev.get("type") for ev in events])
        self.assertEqual(events[-1]["status"], "awaiting_storyboard_confirm")

    async def test_rebuild_storyboard_without_copywriting_refuses(self):
        project = _make_project(status="waiting_confirm")
        project.copywriting = {}
        events = await self._collect(tools_v2.run_rebuild_storyboard(project, None))
        kinds = [ev.get("type") for ev in events]
        self.assertIn("error", kinds)
        self.assertEqual(events[-1]["status"], "awaiting_copywriting_confirm")

    async def test_generate_segments_requires_storyboard(self):
        project = _make_project(status="waiting_confirm")
        events = await self._collect(tools_v2.run_generate_segments(project, None))
        kinds = [ev.get("type") for ev in events]
        self.assertIn("error", kinds)
        error = next(ev for ev in events if ev.get("type") == "error")
        self.assertIn("rebuild_storyboard", error["message"])
        self.assertEqual(events[-1]["status"], "awaiting_storyboard_confirm")

    async def test_generate_segments_skips_all_done_unless_asked(self):
        project = _with_storyboard(_make_project())
        project.voice = {"status": "selected", "voice_id": "voice_01_female_fresh",
                         "name": "清新探索女声", "version": 1,
                         "reference_sha256": "sha"}
        calls = {"generate": 0}

        async def fake_media_confirm(project_, provider, voice_id, bgm_id,
                                     explicit_none, candidate):
            calls["generate"] += 1
            yield {"type": "done", "status": "video_ready"}

        with mock.patch.object(P, "merge_segment_results",
                               return_value={"seg1": {"status": "completed"}}), \
                mock.patch.object(tools_v2, "run_media_confirm",
                                  new=fake_media_confirm):
            events = await self._collect(
                tools_v2.run_generate_segments(project, None, "继续"))
            self.assertEqual(calls["generate"], 0)
            self.assertEqual(events[-1]["status"], "video_ready")

            events = await self._collect(
                tools_v2.run_generate_segments(project, None, "重新生成镜头"))
            self.assertEqual(calls["generate"], 1)

    async def test_compose_requires_all_segments(self):
        project = _with_storyboard(_make_project())
        calls = {"render": 0}

        async def fake_render(project_, provider):
            calls["render"] += 1
            yield {"type": "done", "status": "completed"}

        with mock.patch.object(P, "merge_segment_results",
                               return_value={"seg1": {"status": "failed"}}), \
                mock.patch.object(tools_v2, "run_render", new=fake_render):
            events = await self._collect(tools_v2.run_compose_video(project, None))
        self.assertEqual(calls["render"], 0)
        error = next(ev for ev in events if ev.get("type") == "error")
        self.assertIn("generate_segments", error["message"])

        with mock.patch.object(P, "merge_segment_results",
                               return_value={"seg1": {"status": "completed"}}), \
                mock.patch.object(tools_v2, "run_render", new=fake_render):
            events = await self._collect(tools_v2.run_compose_video(project, None))
        self.assertEqual(calls["render"], 1)
        self.assertEqual(events[-1]["status"], "completed")


class EditMediaValidationTests(unittest.TestCase):
    def setUp(self):
        self._old_storage = P.STORAGE
        P.STORAGE = _FakeStorage()
        self.project = _make_project()

    def tearDown(self):
        P.STORAGE = self._old_storage

    def test_copywriting_edit_keeps_bgm_selection(self):
        """BGM 与文案无关：改文案/重新拆分镜后不该让用户重选配乐。"""
        self.project.music = {
            "status": "selected", "version": 1,
            "recommendation_status": "none", "recommendation": None,
            "selected": {"bgm_id": "bgm_05", "title": "Classical vibes 4"},
        }
        tools_v2.apply_edit_copywriting(self.project, {"text": "【0-15s】新文案。"})
        self.assertEqual(self.project.music["status"], "selected")
        self.assertEqual(self.project.music["selected"]["bgm_id"], "bgm_05")

    def test_unknown_bgm_id_is_rejected(self):
        with self.assertRaises(ValueError) as caught:
            tools_v2.apply_edit_media(self.project, {"bgm_id": "bgm_not_exist"})
        self.assertIn("bgm_not_exist", str(caught.exception))

    def test_valid_bgm_invalidates_completed_render(self):
        project = _with_completed_final(_make_project())
        bgm = {"bgm_id": "bgm_05", "title": "Classical vibes 4"}
        with mock.patch.object(media_catalog, "find_bgm", return_value=bgm), \
                mock.patch.object(P, "merge_segment_results",
                                  return_value={"seg1": {"status": "completed"}}):
            result, events = tools_v2.apply_edit_media(
                project, {"bgm_id": "bgm_05"})
        self.assertTrue(result["ok"])
        self.assertEqual(result["bgm"], "Classical vibes 4")
        # 换了 BGM，旧成片必须退出「已完成」，否则 agent 会以为不用再合成
        self.assertEqual(project.final_video.get("status"), "none")
        self.assertEqual(project.status, "video_ready")
        self.assertEqual(result["stage"], 7)


class ConductorRecoveryFlowTests(unittest.IsolatedAsyncioTestCase):
    """端到端：改完文案后前端 step 仍为 8，用户说「再合成」。"""

    def setUp(self):
        self._old_storage = P.STORAGE
        P.STORAGE = _FakeStorage()
        self.project = _make_project(status="waiting_confirm")
        self.project.storyboard = {}
        self.project.music = {"status": "none", "version": 0,
                              "recommendation_status": "none", "recommendation": None}

    def tearDown(self):
        P.STORAGE = self._old_storage

    async def test_advance_from_stale_step8_rebuilds_storyboard(self):
        from app.pipeline import model_client as mc

        calls = {"copy": 0}

        async def fake_stream_chat(provider, messages, tools=None):
            yield "content", "文案改过后分镜已作废，我先重新拆分镜"
            yield "final", {
                "role": "assistant", "content": "文案改过后分镜已作废，我先重新拆分镜",
                "tool_calls": [{"id": "c1", "type": "function", "function": {
                    "name": "advance", "arguments": "{}"}}],
            }

        async def fake_copywriting_confirm(project_, provider, text):
            calls["copy"] += 1
            _with_storyboard(project_)
            project_.status = "waiting_storyboard_confirm"
            yield {"type": "storyboard", "theme": "西湖", "shots": []}
            yield {"type": "done", "status": "awaiting_storyboard_confirm"}

        events = []
        with mock.patch.object(mc, "stream_chat", new=fake_stream_chat), \
                mock.patch.object(tools_v2, "run_copywriting_confirm",
                                  new=fake_copywriting_confirm):
            async for ev in conductor.run_agent_chat(
                    {"model": "x"}, self.project, "再合成", 8, []):
                events.append(ev)

        self.assertEqual(calls["copy"], 1, "过期 step 8 不能再报「不可推进」")
        self.assertTrue(any(ev.get("type") == "stage" and ev.get("step") == 4
                            for ev in events))
        self.assertEqual(events[-1]["status"], "awaiting_storyboard_confirm")
        self.assertFalse(any(ev.get("type") == "final" for ev in events))

    async def test_blocked_downstream_tool_lets_model_choose_right_tool(self):
        """分镜为空时模型先调 generate_segments 会被拦，随即改调 rebuild_storyboard。"""
        from app.pipeline import model_client as mc

        calls = {"n": 0, "copy": 0}

        async def fake_stream_chat(provider, messages, tools=None):
            calls["n"] += 1
            if calls["n"] == 1:
                yield "final", {
                    "role": "assistant", "content": "",
                    "tool_calls": [{"id": "c1", "type": "function", "function": {
                        "name": "generate_segments", "arguments": "{}"}}],
                }
            else:
                yield "final", {
                    "role": "assistant", "content": "",
                    "tool_calls": [{"id": "c2", "type": "function", "function": {
                        "name": "rebuild_storyboard", "arguments": "{}"}}],
                }

        async def fake_copywriting_confirm(project_, provider, text):
            calls["copy"] += 1
            _with_storyboard(project_)
            project_.status = "waiting_storyboard_confirm"
            yield {"type": "storyboard", "theme": "西湖", "shots": []}
            yield {"type": "done", "status": "awaiting_storyboard_confirm"}

        events = []
        with mock.patch.object(mc, "stream_chat", new=fake_stream_chat), \
                mock.patch.object(tools_v2, "run_copywriting_confirm",
                                  new=fake_copywriting_confirm):
            async for ev in conductor.run_agent_chat(
                    {"model": "x"}, self.project, "继续生成", 4, []):
                events.append(ev)

        self.assertEqual(calls["copy"], 1)
        blocked = [ev for ev in events
                   if ev.get("type") == "tool_result" and ev.get("ok") is False]
        self.assertTrue(blocked)
        self.assertIn("rebuild_storyboard", blocked[0]["summary"])
        self.assertIn("storyboard", [ev.get("type") for ev in events])
        self.assertEqual(events[-1]["status"], "awaiting_storyboard_confirm")

    async def test_rebuild_storyboard_tool_after_copywriting_edit(self):
        from app.pipeline import model_client as mc

        calls = {"copy": 0}

        async def fake_stream_chat(provider, messages, tools=None):
            yield "content", "分镜我重新拆一版给你看"
            yield "final", {
                "role": "assistant", "content": "分镜我重新拆一版给你看",
                "tool_calls": [{"id": "c1", "type": "function", "function": {
                    "name": "rebuild_storyboard", "arguments": "{}"}}],
            }

        async def fake_copywriting_confirm(project_, provider, text):
            calls["copy"] += 1
            _with_storyboard(project_)
            project_.status = "waiting_storyboard_confirm"
            yield {"type": "storyboard", "theme": "西湖", "shots": []}
            yield {"type": "done", "status": "awaiting_storyboard_confirm"}

        events = []
        with mock.patch.object(mc, "stream_chat", new=fake_stream_chat), \
                mock.patch.object(tools_v2, "run_copywriting_confirm",
                                  new=fake_copywriting_confirm):
            async for ev in conductor.run_agent_chat(
                    {"model": "x"}, self.project, "分镜先给我看看", 4, []):
                events.append(ev)

        self.assertEqual(calls["copy"], 1)
        kinds = [ev.get("type") for ev in events]
        self.assertIn("storyboard", kinds)
        self.assertEqual(events[-1]["status"], "awaiting_storyboard_confirm")


class FullRecoveryChainTests(unittest.IsolatedAsyncioTestCase):
    """改文案后从零把下游重新跑一遍：拆分镜 → 音色卡 → 生成镜头 → 合成成片。"""

    def setUp(self):
        self._old_storage = P.STORAGE
        P.STORAGE = _FakeStorage()
        self.project = _make_project(status="waiting_confirm")
        self.project.voice = {"status": "selected", "voice_id": "voice_01_female_fresh",
                              "name": "清新探索女声", "version": 1,
                              "reference_sha256": "sha"}

    def tearDown(self):
        P.STORAGE = self._old_storage

    async def _advance(self, step, message):
        return [ev async for ev in tools_v2.run_advance(
            self.project, None, step, message)]

    async def test_rebuild_generate_compose_chain(self):
        state_box = {"segments_done": False}

        def fake_merge_segment_results(project_):
            if state_box["segments_done"]:
                return {"seg1": {"status": "completed"}}
            return {}

        async def fake_copywriting_confirm(project_, provider, text):
            _with_storyboard(project_)
            project_.status = "waiting_storyboard_confirm"
            yield {"type": "storyboard", "theme": "西湖", "shots": []}
            yield {"type": "done", "status": "awaiting_storyboard_confirm"}

        async def fake_storyboard_confirm(project_, provider, shots):
            yield {"type": "media", "voices": [], "bgm": []}
            yield {"type": "done", "status": "awaiting_media_confirm"}

        async def fake_media_confirm(project_, provider, voice_id, bgm_id,
                                     explicit_none, candidate):
            state_box["segments_done"] = True
            project_.status = "video_ready"
            yield {"type": "done", "status": "video_ready"}

        async def fake_render(project_, provider):
            project_.status = "completed"
            yield {"type": "final", "video": {}}
            yield {"type": "done", "status": "completed"}

        with mock.patch.object(tools_v2, "run_copywriting_confirm",
                               new=fake_copywriting_confirm), \
                mock.patch.object(tools_v2, "run_storyboard_confirm",
                                  new=fake_storyboard_confirm), \
                mock.patch.object(tools_v2, "run_media_confirm",
                                  new=fake_media_confirm), \
                mock.patch.object(tools_v2, "run_render", new=fake_render), \
                mock.patch.object(P, "merge_segment_results",
                                  new=fake_merge_segment_results):
            # 前端 step 还停在 8：真实阶段是「文案待确认」→ 先重新拆分镜
            events = await self._advance(8, "再合成")
            self.assertEqual(events[-1]["status"], "awaiting_storyboard_confirm")
            self.assertEqual(state.resolve_step(self.project, 5), 5)

            # 分镜确认 → 音色配乐卡
            events = await self._advance(5, "继续")
            self.assertEqual(events[-1]["status"], "awaiting_media_confirm")
            self.assertEqual(state.resolve_step(self.project, 6), 6)

            # 音色已选 → 生成镜头
            events = await self._advance(6, "继续生成")
            self.assertEqual(events[-1]["status"], "video_ready")
            self.assertEqual(state.resolve_step(self.project, 7), 7)

            # 全部镜头完成 → 合成成片
            events = await self._advance(7, "继续合成")
            self.assertEqual(events[-1]["status"], "completed")
            self.assertEqual(state.resolve_step(self.project, 8), 8)


if __name__ == "__main__":
    unittest.main()
