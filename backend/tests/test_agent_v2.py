# -*- coding: utf-8 -*-
"""Agent v2 编排层单元测试（unittest，不依赖 pytest / 数据库）。

覆盖：状态摘要 / 改卡 / 回退 / 编排循环（mock 模型）/ 阶段解析与下游作废。
"""
import asyncio
import os
import sys
import unittest
from unittest import mock

BACKEND = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if BACKEND not in sys.path:
    sys.path.insert(0, BACKEND)

from app.domain import project as P  # noqa: E402


class _FakeStorage:
    """内存存储，避免测试写磁盘（Project.dump 的落盘目标）。"""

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


def _make_project():
    return P.Project("p_test_agent_v2", {
        "city": "杭州", "location": "西湖", "scene_type": "景区推荐",
        "theme": "西湖宣传片", "audience": "18-35岁年轻游客", "style": "大气唯美",
        "duration_s": 60, "aspect_ratio": "9:16", "resolution": "1080p",
        "mode": "story", "language": "中文",
    })


def _seed_content(p):
    p.planning = {
        "outline": [{"index": 0, "section": "开篇", "title": "初见西湖",
                     "content": "清晨的西湖", "duration_s": 15}],
        "shot_wishlist": [{"shot_index": 1, "subject": "西湖全景",
                           "shot_size": "大远景", "time_of_day": "清晨"}],
        "visual_style_bible": {"tone": "大气唯美", "people": "人物背影"},
    }
    p.copywriting = {"titles": ["西湖"], "hashtags": ["#西湖"],
                     "paragraphs": [{"idx": 1, "text": "你好，西湖。", "duration_s": 15}]}
    p.storyboard = {
        "theme": "西湖",
        "storyboard_version": 4,
        "scenes": [{"scene_id": "s1", "shot_list": [
            {"shot_id": 1, "duration_s": 5, "narration": "你好西湖",
             "prompt": "西湖全景，晨光", "shot_size": "全景", "subject": "西湖"}]}],
        "segments": [{"segment_id": "seg1", "shot_ids": [1], "status": "pending"}],
    }
    p.reference_candidates = [{"candidate_id": "c1", "shot_index": 1,
                               "title": "西湖晨景", "image_url": "/x.jpg"}]
    p.reference_assets = [{"asset_id": "a1"}]


class StateTests(unittest.TestCase):
    def setUp(self):
        self._old_storage = P.STORAGE
        P.STORAGE = _FakeStorage()
        self.project = _make_project()
        _seed_content(self.project)
        # 种子项目是一个「文案待确认」的项目：阶段以项目状态为准
        self.project.status = "waiting_confirm"

    def tearDown(self):
        P.STORAGE = self._old_storage

    def test_build_digest_counts(self):
        from app.agent import state
        d = state.build_digest(self.project, 4)
        self.assertEqual(d["stage"], 4)
        self.assertEqual(d["client_step"], 4)
        self.assertEqual(d["plan"]["outline_count"], 1)
        self.assertEqual(d["plan"]["shot_count"], 1)
        self.assertEqual(d["copywriting"]["paragraph_count"], 1)
        self.assertEqual(d["storyboard"]["shot_count"], 1)
        self.assertEqual(d["segments"]["total"], 1)
        self.assertEqual(d["params"]["city"], "杭州")
        # 选图阶段摘要里要能看出哪些镜头还缺图，模型才不会直接推过去
        self.assertEqual(d["references"]["missing_shots"], [])

    def test_build_digest_lists_shots_without_reference_images(self):
        from app.agent import state
        self.project.planning["shot_wishlist"].append({
            "shot_index": 2, "subject": "北山街梧桐", "shot_size": "中景",
            "time_of_day": "午后",
        })
        d = state.build_digest(self.project, 3)
        self.assertEqual(d["references"]["missing_shots"], [2])

    def test_resolve_step_uses_project_state_not_client_step(self):
        """前端 step 可能已过期（改文案后还停在 8），阶段必须看项目状态。"""
        from app.agent import state
        self.assertEqual(state.resolve_step(self.project, 8), 4)
        self.project.status = "waiting_storyboard_confirm"
        # 5/6 共用等待分镜确认的状态：前端现场优先
        self.assertEqual(state.resolve_step(self.project, 5), 5)
        self.assertEqual(state.resolve_step(self.project, 6), 6)
        # 前端 step 过期时按数据推断（有分镜片段 → 下一步生成镜头）
        self.assertEqual(state.resolve_step(self.project, 8), 6)
        self.project.storyboard = {}
        self.assertEqual(state.resolve_step(self.project, 8), 5)
        self.project.status = "completed"
        self.assertEqual(state.resolve_step(self.project, 4), 8)

    def test_resolve_step_failed_recovery(self):
        """失败状态按项目里实际剩到哪一步推断，便于 agent 自主恢复。"""
        from app.agent import state
        self.project.status = "failed"
        self.project.storyboard = {}
        self.assertEqual(state.resolve_step(self.project, 8), 4)
        self.project.copywriting = {}
        self.project.reference_assets = []
        self.project.reference_candidates = []
        self.assertEqual(state.resolve_step(self.project, 8), 2)

    def test_read_card_unknown(self):
        from app.agent import state
        self.assertEqual(state.read_card(self.project, "nope")["kind"], "unknown")

    def test_apply_edit_copywriting(self):
        from app.agent import tools_v2
        result, events = tools_v2.apply_edit_copywriting(
            self.project, {"text": "【0-15s】新文案内容，改了。"})
        self.assertEqual(events[0]["type"], "card_updated")
        self.assertEqual(events[0]["card"], "copywriting")
        # 改文案后必须停在「待确认文案」：否则 /agent/copywriting/confirm 会 409
        self.assertEqual(self.project.status, "waiting_confirm")
        self.assertEqual(self.project.storyboard, {})  # 下游分镜作废
        # 工具结果要把「作废了哪些下游 / 下一步」告诉模型，否则它会以为都还在
        self.assertEqual(result["stage"], 4)
        self.assertIn("storyboard", result["invalidated"])
        self.assertIn("rebuild_storyboard", result["next"])

    def test_apply_edit_plan_changed_shots_requires_new_references(self):
        from app.agent import tools_v2
        result, events = tools_v2.apply_edit_plan(self.project, {"shots": [
            {"shot_index": 1, "subject": "断桥残雪", "shot_size": "全景",
             "time_of_day": "清晨"}]})
        self.assertEqual(events[0]["card"], "plan")
        self.assertTrue(result["shots_changed"])
        self.assertEqual(self.project.status, "waiting_brief_confirm")
        self.assertEqual(self.project.reference_candidates, [])
        self.assertIn("references", result["invalidated"])

    def test_apply_edit_plan_style_only_keeps_references_and_copywriting(self):
        from app.agent import tools_v2
        before_refs = list(self.project.reference_candidates)
        before_cw = dict(self.project.copywriting)
        result, _ = tools_v2.apply_edit_plan(
            self.project, {"style": {"tone": "水墨诗意"}})
        self.assertFalse(result["shots_changed"])
        self.assertEqual(self.project.reference_candidates, before_refs)
        self.assertEqual(self.project.copywriting, before_cw)
        self.assertEqual(self.project.storyboard, {})
        self.assertEqual(self.project.status, "waiting_confirm")

    def test_apply_edit_plan_style_at_skeleton_stage_keeps_skeleton_stage(self):
        """骨架阶段（还没确认参考图）改风格，不能直接跳到文案阶段。"""
        from app.agent import tools_v2
        self.project.status = "waiting_brief_confirm"
        self.project.reference_candidates = []
        self.project.reference_assets = []
        self.project.copywriting = {}
        self.project.storyboard = {}
        result, _ = tools_v2.apply_edit_plan(
            self.project, {"style": {"tone": "青春活力"}})
        self.assertEqual(self.project.status, "waiting_brief_confirm")
        self.assertEqual(result["stage"], 2)

    def test_edit_storyboard_without_storyboard_gives_guidance(self):
        from app.agent import tools_v2
        self.project.storyboard = {}
        with self.assertRaises(ValueError) as caught:
            tools_v2.apply_edit_storyboard(self.project, {"shots": [{"shot_id": 1}]})
        self.assertIn("rebuild_storyboard", str(caught.exception))

    def test_apply_rollback_clears_downstream(self):
        from app.agent import tools_v2
        result, events, terminal, _ = tools_v2.apply_rollback(
            self.project, {"stage": 4})
        self.assertTrue(result["ok"])
        self.assertEqual(events[0]["type"], "rollback")
        self.assertEqual(self.project.storyboard, {})
        self.assertEqual(self.project.segment_tasks, [])
        self.assertEqual(self.project.status, "waiting_confirm")
        self.assertEqual(result["stage"], 4)

    def test_apply_rollback_to_plan_clears_references(self):
        from app.agent import tools_v2
        tools_v2.apply_rollback(self.project, {"stage": 2})
        self.assertEqual(self.project.reference_candidates, [])
        self.assertEqual(self.project.status, "waiting_brief_confirm")

    def test_exec_fast_read_state(self):
        from app.agent import tools_v2
        result, events, terminal, fields = tools_v2.exec_fast(
            self.project, "read_state", {}, 4)
        self.assertEqual(events, [])
        self.assertEqual(terminal, None)
        self.assertEqual(result["stage"], 4)


class ConductorTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self._old_storage = P.STORAGE
        P.STORAGE = _FakeStorage()
        self.project = _make_project()
        _seed_content(self.project)

    def tearDown(self):
        P.STORAGE = self._old_storage

    def _seed_reference_stage(self):
        """阶段 3：镜头 1 有候选图、镜头 2 一张都没有（线上事故现场）。"""
        self.project.planning["shot_wishlist"].append({
            "shot_index": 2, "subject": "北山街梧桐", "shot_size": "中景",
            "time_of_day": "午后",
        })
        self.project.copywriting = {}
        self.project.script = {}
        self.project.status = "waiting_reference_confirm"

    async def test_search_intent_at_reference_stage_reruns_search(self):
        """事故回归：用户说「你再去找一下参考图」，模型却调 advance —— 必须只补搜，不推进。"""
        from app.agent import conductor
        from app.pipeline import model_client as mc

        self._seed_reference_stage()
        calls = {"advance": 0, "search": 0, "shot_index": "unset"}

        async def fake_stream_chat(provider, messages, tools=None):
            yield "content", "我去重新找图"
            yield "final", {
                "role": "assistant", "content": "我去重新找图",
                "tool_calls": [{"id": "c1", "type": "function", "function": {
                    "name": "advance", "arguments": "{}"}}],
            }

        async def fake_advance(project, provider, step, message=""):
            calls["advance"] += 1
            yield {"type": "done", "status": "failed"}

        async def fake_search(project, provider, shot_index=None):
            calls["search"] += 1
            calls["shot_index"] = shot_index
            yield {"type": "phase", "text": "补搜", "started_at": 0}
            yield {"type": "references", "shots": [], "recommended": {}, "total": 0}
            yield {"type": "done", "status": "awaiting_reference_confirm"}

        events = []
        with mock.patch.object(mc, "stream_chat", new=fake_stream_chat), \
                mock.patch.object(conductor.tools_v2, "run_advance", new=fake_advance), \
                mock.patch.object(conductor, "run_reference_search", new=fake_search):
            async for ev in conductor.run_agent_chat(
                    {"model": "x"}, self.project, "你再去找一下参考图", 3, []):
                events.append(ev)

        self.assertEqual(calls["advance"], 0, "找图意图不能走 advance")
        self.assertEqual(calls["search"], 1, "找图意图必须转成重新检索")
        self.assertIsNone(calls["shot_index"])
        kinds = [e.get("type") for e in events]
        self.assertIn("references", kinds)
        self.assertNotIn("copywriting", kinds)
        self.assertEqual(events[-1]["status"], "awaiting_reference_confirm")

    async def test_advance_without_intent_is_not_executed_at_reference_stage(self):
        """非推进、非找图的一句话：advance 连续两次被拦，最后只提议，不执行。"""
        from app.agent import conductor
        from app.pipeline import model_client as mc

        self._seed_reference_stage()
        calls = {"advance": 0}

        async def fake_stream_chat(provider, messages, tools=None):
            yield "content", "我看看"
            yield "final", {
                "role": "assistant", "content": "我看看",
                "tool_calls": [{"id": "c1", "type": "function", "function": {
                    "name": "advance", "arguments": "{}"}}],
            }

        async def fake_advance(project, provider, step, message=""):
            calls["advance"] += 1
            yield {"type": "done", "status": "failed"}

        events = []
        with mock.patch.object(mc, "stream_chat", new=fake_stream_chat), \
                mock.patch.object(conductor.tools_v2, "run_advance", new=fake_advance):
            async for ev in conductor.run_agent_chat(
                    {"model": "x"}, self.project, "这个选图卡里都有哪些图？", 3, []):
                events.append(ev)

        self.assertEqual(calls["advance"], 0, "没有推进意图时不能执行 advance")
        kinds = [e.get("type") for e in events]
        self.assertNotIn("phase", kinds)
        self.assertNotIn("copywriting", kinds)
        self.assertEqual(events[-1]["status"], "awaiting_input")
        answers = "".join(e.get("text", "") for e in events if e.get("type") == "answer")
        self.assertIn("参考图", answers)

    async def test_search_references_tool_targets_requested_shot(self):
        from app.agent import conductor
        from app.pipeline import model_client as mc

        self._seed_reference_stage()
        calls = {}

        async def fake_stream_chat(provider, messages, tools=None):
            yield "final", {
                "role": "assistant", "content": "",
                "tool_calls": [{"id": "c1", "type": "function", "function": {
                    "name": "search_references", "arguments": '{"shot_index": 2}'}}],
            }

        async def fake_search(project, provider, shot_index=None):
            calls["shot_index"] = shot_index
            yield {"type": "references", "shots": [], "recommended": {}, "total": 0}
            yield {"type": "done", "status": "awaiting_reference_confirm"}

        events = []
        with mock.patch.object(mc, "stream_chat", new=fake_stream_chat), \
                mock.patch.object(conductor, "run_reference_search", new=fake_search):
            async for ev in conductor.run_agent_chat(
                    {"model": "x"}, self.project, "镜头 2 没有图，重新搜一下这个镜头", 3, []):
                events.append(ev)

        self.assertEqual(calls["shot_index"], 2)
        self.assertEqual(events[-1]["status"], "awaiting_reference_confirm")

    async def test_search_intent_fallback_when_model_calls_no_tool(self):
        """模型只回一句「好的我再找找」却没调工具时，也要真的执行补搜。"""
        from app.agent import conductor
        from app.pipeline import model_client as mc

        self._seed_reference_stage()
        calls = {"search": 0}

        async def fake_stream_chat(provider, messages, tools=None):
            yield "content", "好的，我再找一下"
            yield "final", {"role": "assistant", "content": "好的，我再找一下"}

        async def fake_search(project, provider, shot_index=None):
            calls["search"] += 1
            yield {"type": "references", "shots": [], "recommended": {}, "total": 0}
            yield {"type": "done", "status": "awaiting_reference_confirm"}

        events = []
        with mock.patch.object(mc, "stream_chat", new=fake_stream_chat), \
                mock.patch.object(conductor, "run_reference_search", new=fake_search):
            async for ev in conductor.run_agent_chat(
                    {"model": "x"}, self.project, "你再去找一下参考图", 3, []):
                events.append(ev)

        self.assertEqual(calls["search"], 1)
        self.assertIn("references", [e.get("type") for e in events])
        self.assertEqual(events[-1]["status"], "awaiting_reference_confirm")

    async def test_advance_with_proceed_intent_still_runs_confirm(self):
        from app.agent import conductor
        from app.pipeline import model_client as mc

        self._seed_reference_stage()
        calls = {"advance": 0, "stage": None}

        async def fake_stream_chat(provider, messages, tools=None):
            yield "final", {
                "role": "assistant", "content": "",
                "tool_calls": [{"id": "c1", "type": "function", "function": {
                    "name": "advance", "arguments": "{}"}}],
            }

        async def fake_advance(project, provider, step, message=""):
            calls["advance"] += 1
            calls["stage"] = step
            yield {"type": "done", "status": "awaiting_copywriting_confirm"}

        events = []
        with mock.patch.object(mc, "stream_chat", new=fake_stream_chat), \
                mock.patch.object(conductor.tools_v2, "run_advance", new=fake_advance):
            async for ev in conductor.run_agent_chat(
                    {"model": "x"}, self.project, "确认参考图，继续", 3, []):
                events.append(ev)

        self.assertEqual(calls["advance"], 1)
        self.assertEqual(calls["stage"], 3)
        self.assertEqual(events[-1]["status"], "awaiting_copywriting_confirm")

    async def test_stale_client_step_is_corrected_by_stage_event(self):
        """前端还停在 8，但项目已被改文案重置到 4：先发 stage 事件纠正，再按真实阶段回。"""
        from app.agent import conductor
        from app.pipeline import model_client as mc

        self.project.storyboard = {}
        self.project.music = {"status": "none", "version": 0,
                              "recommendation_status": "none", "recommendation": None}
        self.project.status = "waiting_confirm"

        async def fake_stream_chat(provider, messages, tools=None):
            yield "content", "我先确认一下当前状态"
            yield "final", {"role": "assistant", "content": "我先确认一下当前状态"}

        events = []
        with mock.patch.object(mc, "stream_chat", new=fake_stream_chat):
            async for ev in conductor.run_agent_chat(
                    {"model": "x"}, self.project, "再合成", 8, []):
                events.append(ev)

        stages = [e.get("step") for e in events if e.get("type") == "stage"]
        self.assertEqual(stages[0], 4)

    def test_chat_tools_expose_recovery_tools(self):
        from app.agent import tools_v2
        names = [t["function"]["name"] for t in tools_v2.chat_tools()]
        for expected in ("search_references", "rebuild_storyboard",
                         "generate_segments", "compose_video", "advance"):
            self.assertIn(expected, names)

    async def test_edit_turn_emits_card_updated_and_done(self):
        from app.agent import conductor
        from app.pipeline import model_client as mc

        self.project.status = "waiting_confirm"
        calls = {"n": 0}

        async def fake_stream_chat(provider, messages, tools=None):
            calls["n"] += 1
            if calls["n"] == 1:
                yield "content", "我来改文案"
                yield "final", {
                    "role": "assistant", "content": "我来改文案",
                    "tool_calls": [{"id": "c1", "type": "function", "function": {
                        "name": "edit_copywriting",
                        "arguments": '{"text": "【0-15s】改好的新文案。"}'}}],
                }
            else:
                yield "content", "改好了"
                yield "final", {"role": "assistant", "content": "改好了"}

        events = []
        with mock.patch.object(mc, "stream_chat", new=fake_stream_chat):
            async for ev in conductor.run_agent_chat(
                    {"model": "deepseek-v4-pro-ga-260813"}, self.project,
                    "把文案改一下", 8, []):
                events.append(ev)

        kinds = [e.get("type") for e in events]
        self.assertIn("card_updated", kinds)
        self.assertIn("done", kinds)
        done = events[-1]
        self.assertEqual(done["status"], "awaiting_input")
        self.assertTrue(self.project.copywriting.get("paragraphs"))
        # 改完文案后要发 stage 事件把前端从 4 之后的旧阶段拉回来
        self.assertTrue(any(e.get("type") == "stage" and e.get("step") == 4
                            for e in events))

    async def test_advance_expensive_requires_proceed(self):
        from app.agent import conductor
        from app.pipeline import model_client as mc

        calls = {"n": 0}

        async def fake_stream_chat(provider, messages, tools=None):
            calls["n"] += 1
            yield "content", "要开始生成吗"
            yield "final", {
                "role": "assistant", "content": "要开始生成吗",
                "tool_calls": [{"id": "c1", "type": "function", "function": {
                    "name": "advance", "arguments": "{}"}}],
            }

        events = []
        with mock.patch.object(mc, "stream_chat", new=fake_stream_chat):
            async for ev in conductor.run_agent_chat(
                    {"model": "x"}, self.project, "帮我看看这个文案怎么样", 6, []):
                events.append(ev)

        kinds = [e.get("type") for e in events]
        # 用户没有「继续/生成」意图，advance 在阶段⑥（生成镜头）被拦下，只提议。
        self.assertNotIn("phase", kinds)
        self.assertIn("done", kinds)

    def test_is_proceed(self):
        from app.agent import conductor
        self.assertTrue(conductor._is_proceed("继续生成"))
        self.assertTrue(conductor._is_proceed("就这样，确认吧"))
        self.assertTrue(conductor._is_proceed("行"))
        self.assertFalse(conductor._is_proceed("帮我把文案改温柔一点"))
        # 事故回归：「找图 / 换图 」永远不能被当成「推进到下一步」
        self.assertFalse(conductor._is_proceed("你再去找一下参考图"))
        self.assertFalse(conductor._is_proceed("这些图不对，再搜一下"))
        self.assertFalse(conductor._is_proceed("把第三张图换一下"))
        # 单字「好 / 行」出现在否定句里也不能误判
        self.assertFalse(conductor._is_proceed("这张图不好，重新找一张"))
        self.assertFalse(conductor._is_proceed("这条不行，换一个"))
        self.assertFalse(conductor._is_proceed("先不继续"))
        self.assertFalse(conductor._is_proceed("不可以继续"))
        self.assertTrue(conductor._is_force_proceed("不用找了，就用这些继续"))
        self.assertTrue(conductor._is_search_intent("镜头 2 没图，重新搜一下"))


class StreamingTests(unittest.IsolatedAsyncioTestCase):
    async def test_reasoning_and_content_split_into_blocks(self):
        """思考（reasoning_content）与正文（content）必须拆成两个 thinking 块，
        且思考不被计入 content_parts（否则会被 promote_answer 混进正文）。"""
        from app.agent import streaming
        from app.pipeline import model_client as mc

        async def fake_stream_chat(provider, messages, tools=None):
            yield "reasoning", "这是思考"
            yield "content", "这是正文"
            yield "final", {"role": "assistant", "content": "这是正文"}

        content_parts = []
        events = []
        with mock.patch.object(mc, "stream_chat", new=fake_stream_chat):
            async for ev_type, payload in streaming.stream_chat_events(
                    {"model": "x"}, [], [], content_parts=content_parts):
                events.append((ev_type, payload))

        self.assertIn(("thinking", "这是思考"), events)
        self.assertIn(("thinking", "这是正文"), events)
        self.assertEqual(content_parts, ["这是正文"])
        self.assertEqual(sum(1 for e in events if e[0] == "thinking_start"), 2)
        self.assertEqual(sum(1 for e in events if e[0] == "thinking_end"), 2)


class ResolutionCapabilityTests(unittest.TestCase):
    """fast 版最高 720p：请求 1080p 必须自动降级，否则每个镜头都会被接口 400 打回。"""

    def test_fast_model_clamps_1080p(self):
        from app.pipeline import ark_client
        provider = {"model": "doubao-seedance-2-0-fast-260128"}
        self.assertEqual(ark_client.supported_resolutions(provider), ["480p", "720p"])
        self.assertEqual(ark_client.clamp_resolution(provider, "1080p"), ("720p", True))

    def test_standard_model_keeps_1080p(self):
        from app.pipeline import ark_client
        provider = {"model": "doubao-seedance-2-5-260628"}
        self.assertEqual(ark_client.clamp_resolution(provider, "1080p"), ("1080p", False))

    def test_config_override_wins(self):
        from app.pipeline import ark_client
        provider = {"model": "doubao-seedance-2-5-260628", "resolutions": ["720p"]}
        self.assertEqual(ark_client.clamp_resolution(provider, "1080p"), ("720p", True))


if __name__ == "__main__":
    unittest.main()
