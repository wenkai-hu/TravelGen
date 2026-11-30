# -*- coding: utf-8 -*-
"""「重新找参考图」链路测试（unittest，不依赖 pytest / 数据库 / 真实模型）。

事故背景：参考图没搜到时，用户说「你再去找一下参考图」，agent 回退到阶段 3 后
直接 advance —— 而阶段 3 的 advance 是「确认现有选图 → VLM 分析 → 写文案」，
于是只选了 1 张图就跳到文案，用户失去补搜机会。

修复分两层，这里都要覆盖：
1. 后端新增 search_references（references.run_reference_search）：
   - 默认只补搜还没有候选图的镜头，其它镜头的候选原样保留（merge）；
   - 只更新选图卡、状态仍停在「待确认参考图」，绝不推进；
   - 一张新图都没搜到时恢复原候选并报错，不把已有皮图弄丢。
2. workflow._run_reference_search 支持 shot_indexes / merge 参数。
"""
import os
import sys
import unittest
from unittest import mock

BACKEND = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if BACKEND not in sys.path:
    sys.path.insert(0, BACKEND)

from app.agent import references  # noqa: E402
from app.domain import project as P  # noqa: E402
from app.services import workflow  # noqa: E402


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


def _make_project(status="waiting_reference_confirm"):
    project = P.Project("p_research", {
        "city": "杭州", "location": "西湖", "scene_type": "景区推荐",
        "theme": "西湖宣传片", "duration_s": 60, "mode": "story",
    }, username="alice")
    project.planning = {"shot_wishlist": [
        {"shot_index": 1, "subject": "西湖水面", "shot_size": "大远景",
         "time_of_day": "清晨", "search_queries": ["西湖 清晨 大远景"]},
        {"shot_index": 2, "subject": "北山街梧桐", "shot_size": "中景",
         "time_of_day": "午后", "search_queries": ["北山街 梧桐 午后"]},
    ]}
    project.reference_candidates = [
        {"candidate_id": "old_shot1", "shot_index": 1, "provider": "qianfan_image_search",
         "image_url": "https://x/old1.jpg", "title": "西湖晨景"},
    ]
    project.status = status
    return project


def _candidate(index: int, shot_index: int) -> dict:
    return {
        "candidate_id": f"new_{shot_index}_{index}",
        "shot_index": shot_index,
        "provider": "qianfan_image_search",
        "image_url": f"https://x/new_{shot_index}_{index}.jpg",
        "title": f"镜头{shot_index}候选{index}",
    }


class WorkflowReferenceSearchParamsTests(unittest.IsolatedAsyncioTestCase):
    """workflow._run_reference_search 的 shot_indexes / merge 行为。"""

    def setUp(self):
        self._old_storage = P.STORAGE
        P.STORAGE = _FakeStorage()

    def tearDown(self):
        P.STORAGE = self._old_storage

    def _patches(self, fake_search, vlm=None):
        return [
            mock.patch.object(workflow.model_client, "load_image_search_config",
                              return_value={"name": "qianfan_image_search"}),
            mock.patch.object(workflow.model_client, "load_vlm_config",
                              return_value=vlm),
            mock.patch.object(workflow.reference_search, "search_shot_images",
                              side_effect=fake_search),
            mock.patch.object(workflow.image_index, "recommend_images",
                              return_value=[]),
        ]

    async def _run(self, project, fake_search, **kwargs):
        patches = self._patches(fake_search)
        for patch in patches:
            patch.start()
        try:
            await workflow._run_reference_search(project, None, **kwargs)
        finally:
            for patch in patches:
                patch.stop()

    async def test_merge_only_searches_missing_shot_and_keeps_others(self):
        project = _make_project()
        searched = []

        def fake_search(provider, city, location, shot, top_k=None):
            searched.append(shot["shot_index"])
            return [_candidate(i, shot["shot_index"]) for i in range(6)]

        await self._run(project, fake_search, shot_indexes=[2], merge=True)

        self.assertEqual(searched, [2], "只应重搜缺图的镜头 2")
        ids = [c["candidate_id"] for c in project.reference_candidates]
        self.assertIn("old_shot1", ids, "镜头 1 已有的候选不能被补搜冲掉")
        self.assertTrue(any(cid.startswith("new_2_") for cid in ids))
        self.assertEqual(project.status, "waiting_reference_confirm")

    async def test_merge_keeps_old_candidates_when_target_returns_nothing(self):
        """补搜失败（这个镜头一张都没搜到）时，不能把旧候选丢掉。"""
        project = _make_project()
        project.reference_candidates = [
            {"candidate_id": "old_shot1", "shot_index": 1,
             "image_url": "https://x/old1.jpg", "title": "西湖"},
            {"candidate_id": "old_shot2", "shot_index": 2,
             "image_url": "https://x/old2.jpg", "title": "北山街"},
        ]

        def fake_search(provider, city, location, shot, top_k=None):
            return [_candidate(i, shot["shot_index"]) for i in range(6)] \
                if shot["shot_index"] == 1 else []

        await self._run(project, fake_search, shot_indexes=[2], merge=True)

        ids = [c["candidate_id"] for c in project.reference_candidates]
        self.assertIn("old_shot2", ids)
        self.assertIn("old_shot1", ids)

    async def test_non_merge_replaces_candidates(self):
        project = _make_project()

        def fake_search(provider, city, location, shot, top_k=None):
            return [_candidate(i, shot["shot_index"]) for i in range(6)]

        await self._run(project, fake_search, shot_indexes=[1, 2], merge=False)

        ids = [c["candidate_id"] for c in project.reference_candidates]
        self.assertNotIn("old_shot1", ids)
        self.assertTrue(any(cid.startswith("new_1_") for cid in ids))
        self.assertTrue(any(cid.startswith("new_2_") for cid in ids))


class RunReferenceSearchTests(unittest.IsolatedAsyncioTestCase):
    """references.run_reference_search：只更新选图卡，不推进阶段。"""

    def setUp(self):
        self._old_storage = P.STORAGE
        P.STORAGE = _FakeStorage()

    def tearDown(self):
        P.STORAGE = self._old_storage

    async def _collect(self, project, fake_run, shot_index=None):
        events = []
        with mock.patch.object(workflow, "_run_reference_search", new=fake_run):
            async for ev in references.run_reference_search(
                    project, None, shot_index=shot_index):
                events.append(ev)
        return events

    async def test_missing_shot_targets_only_empty_shots_and_emits_new_card(self):
        project = _make_project()
        calls = {}

        async def fake_run(project_, note=None, shot_indexes=None, merge=False):
            calls["shot_indexes"] = list(shot_indexes or [])
            calls["merge"] = merge
            project_.reference_candidates.append(_candidate(0, 2))
            project_.status, project_.message = "waiting_reference_confirm", "ok"

        events = await self._collect(project, fake_run)
        kinds = [ev["type"] for ev in events]

        self.assertEqual(calls["shot_indexes"], [2])
        self.assertTrue(calls["merge"])
        self.assertIn("references", kinds)
        self.assertEqual(events[-1]["status"], "awaiting_reference_confirm")
        # 重新搜图只是更新选图卡，不能走到文案
        self.assertNotIn("copywriting", kinds)

    async def test_no_new_images_restores_candidates_and_stops(self):
        project = _make_project()
        before = [dict(c) for c in project.reference_candidates]

        async def fake_run(project_, note=None, shot_indexes=None, merge=False):
            # 模拟「一张都没搜到」：候选没变，状态回到待确认
            project_.status, project_.message = "waiting_reference_confirm", "已按镜头需求搜图"

        events = await self._collect(project, fake_run)
        kinds = [ev["type"] for ev in events]

        self.assertNotIn("references", kinds)
        self.assertIn("error", kinds)
        self.assertEqual(events[-1]["status"], "awaiting_reference_confirm")
        self.assertEqual([c["candidate_id"] for c in project.reference_candidates],
                         [c["candidate_id"] for c in before])

    async def test_rejects_search_outside_reference_stage(self):
        project = _make_project(status="analyzing_references")

        async def fake_run(project_, note=None, shot_indexes=None, merge=False):
            raise AssertionError("分析中不应该发起重搜")

        events = await self._collect(project, fake_run)
        self.assertEqual(events[0]["type"], "error")
        self.assertEqual(events[-1]["status"], "awaiting_input")

    async def test_asks_to_confirm_brief_first_at_plan_stage(self):
        """骨架还没确认就要求搜图：先请用户确认骨架，而不是直接开搜。"""
        project = _make_project(status="waiting_brief_confirm")

        async def fake_run(project_, note=None, shot_indexes=None, merge=False):
            raise AssertionError("骨架未确认时不应该搜图")

        events = await self._collect(project, fake_run)
        self.assertEqual(events[0]["type"], "error")
        self.assertIn("骨架", events[0]["message"])
        self.assertEqual(events[-1]["status"], "awaiting_brief_confirm")


class EndToEndReferenceRetryTests(unittest.IsolatedAsyncioTestCase):
    """事故现场端到端回归：用户「再去找一下参考图」必须只是补搜，不能跳到文案。"""

    def setUp(self):
        self._old_storage = P.STORAGE
        P.STORAGE = _FakeStorage()

    def tearDown(self):
        P.STORAGE = self._old_storage

    async def test_advance_tool_turned_into_research_emits_new_reference_card(self):
        from app.agent import conductor
        from app.pipeline import model_client as mc

        project = _make_project()
        project.copywriting = {}

        async def fake_stream_chat(provider, messages, tools=None):
            yield "content", "我去重新找图"
            yield "final", {
                "role": "assistant", "content": "我去重新找图",
                "tool_calls": [{"id": "c1", "type": "function", "function": {
                    "name": "advance", "arguments": "{}"}}],
            }

        async def fake_run_search(project_, note=None, shot_indexes=None, merge=False):
            # 模拟真的搜到镜头 2 的图
            project_.reference_candidates.append(_candidate(0, 2))
            project_.status = "waiting_reference_confirm"
            project_.message = "已重新检索实景图"

        events = []
        with mock.patch.object(mc, "stream_chat", new=fake_stream_chat), \
                mock.patch.object(workflow, "_run_reference_search", new=fake_run_search):
            async for ev in conductor.run_agent_chat(
                    {"model": "x"}, project, "你再去找一下参考图", 3, []):
                events.append(ev)

        kinds = [ev["type"] for ev in events]
        self.assertIn("references", kinds)
        self.assertNotIn("copywriting", kinds)
        self.assertEqual(events[-1]["type"], "done")
        self.assertEqual(events[-1]["status"], "awaiting_reference_confirm")
        self.assertEqual(project.copywriting, {}, "不能因为「再搜一下」自动生成文案")


class AgentReferenceSearchRouteTests(unittest.IsolatedAsyncioTestCase):
    """选图卡「重新找图」按钮的接口：SSE 转发 run_reference_search，不推进阶段。"""

    async def test_route_streams_search_events(self):
        from app.api.routes import agent as agent_api

        project = _make_project()
        calls = {}

        async def fake_search(project_, provider, shot_index=None):
            calls["shot_index"] = shot_index
            yield {"type": "phase", "text": "补搜镜头 2 的实景图", "started_at": 0}
            yield {"type": "references", "shots": [], "recommended": {}, "total": 0}
            yield {"type": "done", "status": "awaiting_reference_confirm"}

        with mock.patch.object(agent_api.workflow, "_owned_project",
                               return_value=project), \
                mock.patch.object(agent_api, "run_reference_search", new=fake_search), \
                mock.patch.object(agent_api.model_client, "load_config",
                                  return_value=None):
            response = await agent_api.agent_reference_search(
                "p_research",
                agent_api.AgentReferenceSearchRequest(shot_index=2),
                user="alice",
            )
            chunks = []
            async for chunk in response.body_iterator:
                chunks.append(chunk if isinstance(chunk, bytes) else chunk.encode())
            body = b"".join(chunks).decode()

        self.assertEqual(calls["shot_index"], 2)
        self.assertIn('"type": "references"', body)
        self.assertIn('"awaiting_reference_confirm"', body)
        self.assertNotIn('"copywriting"', body)


if __name__ == "__main__":
    unittest.main()
