# -*- coding: utf-8 -*-
"""参考图「零结果兜底」测试（unittest，不联网、不依赖数据库/真实模型）。

需求背景：某个镜头首轮搜图 + 换词补搜都拿不到图时，选图卡会显示
「这个镜头没有检索到图片，可以上传自己的图」。产品要求改成：先让模型
把搜索词放宽再搜一轮，并保证该镜头**至少返回 1 张**图。

覆盖：
1. 放宽搜索词的本地规则（_core_subject / _rule_based_relaxed_queries）；
2. LLM 不可用时的降级（generate_fallback_queries 仍返回可用词）；
3. _relaxed_fallback 的三级兜底：VLM 放行 → 只求能下载显示 → 地点级搜索；
4. 集成：_run_reference_search 在该镜头首轮全空时仍产出候选。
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
from app.pipeline import reference_search  # noqa: E402
from app.services import workflow  # noqa: E402

# 线上真实搜不到图的那类镜头：主体极细 + 特写 + 上午
_SPECIFIC_SHOT = {
    "shot_index": 2,
    "subject": "市场商铺里封箱胶带与计算器按键的双手",
    "shot_size": "特写",
    "time_of_day": "上午",
    "search_queries": ["市场商铺 封箱胶带 计算器按键 双手 特写 上午"],
}

RELAXED = ["市场商铺 双手 交易", "市场商铺 实景", "市场商铺"]


def _candidate(n: int, shot_index: int = 2) -> dict:
    return {
        "candidate_id": f"c{n}",
        "shot_index": shot_index,
        "provider": "qianfan_image_search",
        "image_url": f"https://example.com/{n}.jpg",
        "title": f"候选{n}",
    }


def _make_project() -> P.Project:
    return P.Project("p_fallback", {
        "city": "杭州", "location": "四季青服装市场",
        "theme": "市场烟火气", "duration_s": 30, "mode": "story",
    }, username="alice")


class _FakeStorage:
    """内存存储，避免 Project.dump 写磁盘。"""

    def __init__(self):
        self.projects: dict = {}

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


class RelaxedQueryTests(unittest.TestCase):
    """放宽搜索词的生成：LLM 不可用时也必须有一组可用词。"""

    def test_core_subject_drops_shot_size_and_modifiers(self):
        self.assertEqual(
            reference_search._core_subject("市场商铺里封箱胶带与计算器按键的双手"), "双手")
        self.assertEqual(reference_search._core_subject("特写：西湖断桥上的游客"), "游客")
        self.assertEqual(reference_search._core_subject("夕阳下的雷峰塔"), "雷峰塔")

    def test_rule_based_queries_go_from_specific_to_broad(self):
        queries = reference_search._rule_based_relaxed_queries(
            "市场商铺里封箱胶带与计算器按键的双手", "杭州", "四季青服装市场")
        self.assertEqual(queries[0], "杭州 四季青服装市场 双手")
        self.assertEqual(queries[1], "杭州 四季青服装市场")
        self.assertEqual(queries[2], "双手")

    def test_generate_fallback_queries_falls_back_when_llm_missing(self):
        with mock.patch.object(reference_search.model_client, "load_config", return_value=None):
            queries = reference_search.generate_fallback_queries(
                "杭州", "四季青服装市场", _SPECIFIC_SHOT)
        self.assertTrue(queries, "LLM 不可用时必须退回本地规则，不能返回空")
        self.assertEqual(queries[0], "杭州 四季青服装市场 双手")

    def test_generate_fallback_queries_prefers_llm_output(self):
        llm_reply = '["市场商铺 双手 交易", "市场商铺 实景"]'
        with mock.patch.object(reference_search.model_client, "load_config",
                               return_value={"name": "kimi"}), \
             mock.patch.object(reference_search.model_client, "call_model",
                               return_value=llm_reply):
            queries = reference_search.generate_fallback_queries(
                "杭州", "四季青服装市场", _SPECIFIC_SHOT)
        self.assertEqual(queries[:2], ["市场商铺 双手 交易", "市场商铺 实景"])
        self.assertLessEqual(len(queries), 3)


class RelaxedFallbackTests(unittest.IsolatedAsyncioTestCase):
    """_relaxed_fallback 的三级兜底。"""

    def setUp(self):
        self.project = _make_project()
        self.shot = dict(_SPECIFIC_SHOT)

    async def _run(self, *, search_shot_images, vlm_screen, search_images=None,
                   cache_candidate=None):
        patches = [
            mock.patch.object(reference_search, "generate_fallback_queries",
                              return_value=list(RELAXED)),
            mock.patch.object(reference_search, "search_shot_images",
                              side_effect=search_shot_images),
            mock.patch.object(workflow, "_vlm_screen", side_effect=vlm_screen),
        ]
        if search_images is not None:
            patches.append(mock.patch.object(reference_search, "search_images",
                                             side_effect=search_images))
        if cache_candidate is not None:
            patches.append(mock.patch.object(workflow.visual_rag, "cache_candidate",
                                             side_effect=cache_candidate))
        for patch in patches:
            patch.start()
        try:
            return await workflow._relaxed_fallback(
                self.project, "杭州", "四季青服装市场", self.shot,
                {"name": "qianfan_image_search"}, {"name": "vlm"},
                asyncio.Semaphore(2))
        finally:
            for patch in patches:
                patch.stop()

    async def test_returns_vlm_passed_candidates(self):
        passed = [_candidate(1), _candidate(2)]

        async def vlm(project, provider, candidates, slot):
            return list(passed)

        out = await self._run(
            search_shot_images=lambda *a, **k: [_candidate(0)],  # 放宽后搜到原图
            vlm_screen=vlm)
        self.assertEqual([c["candidate_id"] for c in out], ["c1", "c2"])

    async def test_keeps_one_image_when_vlm_rejects_everything(self):
        """放宽后仍被 VLM 全拒 → 降到「能显示」标准，至少留 1 张。"""
        def cache(project_id, candidate, city, location):
            candidate["cached_url"] = f"/assets/references/{project_id}/ref_x.jpg"
            return {"cached_url": candidate["cached_url"]}

        async def vlm(project, provider, candidates, slot):
            return []

        out = await self._run(
            search_shot_images=lambda *a, **k: [_candidate(0), _candidate(1)],
            vlm_screen=vlm,
            cache_candidate=cache)
        self.assertEqual(len(out), 1, "必须恰好保底 1 张，不能是空卡")
        self.assertTrue(out[0].get("cached_url"), "前端要能加载，必须带本地缓存地址")

    async def test_falls_back_to_location_search_when_relaxed_queries_find_nothing(self):
        """放宽词也一条都搜不到 → 退回地点级搜索，仍要出 1 张。"""
        def cache(project_id, candidate, city, location):
            candidate["cached_url"] = "/assets/references/p/ref_y.jpg"
            return {"cached_url": candidate["cached_url"]}

        calls = {"relaxed": 0}

        def fake_shot_search(provider, city, location, shot, top_k=None):
            calls["relaxed"] += 1
            return []  # 放宽词也搜不到

        async def vlm(project, provider, candidates, slot):
            return []

        out = await self._run(
            search_shot_images=fake_shot_search,
            vlm_screen=vlm,
            search_images=lambda *a, **k: [_candidate(9, shot_index=None)],
            cache_candidate=cache)
        self.assertTrue(calls["relaxed"] >= 1, "应先用放宽词搜索")
        self.assertEqual(len(out), 1)

    async def test_returns_empty_only_when_nothing_downloadable(self):
        """所有来源都拿不到图（连下载都失败）才允许返回空 —— 这时前端才提示上传。"""
        async def vlm(project, provider, candidates, slot):
            return []

        def cache(*a, **k):
            raise RuntimeError("download failed")

        out = await self._run(
            search_shot_images=lambda *a, **k: [_candidate(0)],
            vlm_screen=vlm,
            search_images=lambda *a, **k: [],
            cache_candidate=cache)
        self.assertEqual(out, [])


class ReferenceSearchZeroResultTests(unittest.IsolatedAsyncioTestCase):
    """集成：首轮 + 换词补搜全空时，_run_reference_search 仍要为该镜头出图。"""

    def setUp(self):
        self._old_storage = P.STORAGE
        P.STORAGE = _FakeStorage()

    def tearDown(self):
        P.STORAGE = self._old_storage

    async def test_empty_shot_still_gets_a_candidate(self):
        project = _make_project()
        project.planning = {"shot_wishlist": [dict(_SPECIFIC_SHOT)]}

        def fake_search(provider, city, location, shot, top_k=None):
            # 只有放宽后的搜索词能搜到图，原词/换词都搜不到
            if shot.get("search_queries") == RELAXED:
                return [_candidate(1)]
            return []

        async def vlm(project_, provider, candidates, slot):
            return list(candidates)  # VLM 放行

        patches = [
            mock.patch.object(workflow.model_client, "load_image_search_config",
                              return_value={"name": "qianfan_image_search"}),
            mock.patch.object(workflow.model_client, "load_vlm_config",
                              return_value={"name": "vlm"}),
            mock.patch.object(workflow.reference_search, "search_shot_images",
                              side_effect=fake_search),
            mock.patch.object(workflow.reference_search, "regenerate_shot_queries",
                              return_value=["换一批 也搜不到"]),
            mock.patch.object(workflow.reference_search, "generate_fallback_queries",
                              return_value=list(RELAXED)),
            mock.patch.object(workflow, "_vlm_screen", side_effect=vlm),
            mock.patch.object(workflow.image_index, "recommend_images",
                              return_value=[]),
        ]
        for patch in patches:
            patch.start()
        try:
            await workflow._run_reference_search(project, None)
        finally:
            for patch in patches:
                patch.stop()

        self.assertEqual(project.status, "waiting_reference_confirm")
        self.assertTrue(project.reference_candidates, "宽松兜底后不能一张候选都没有")
        self.assertTrue(
            any(c.get("shot_index") == 2 for c in project.reference_candidates),
            "缺图镜头必须拿到专属候选，不能靠通用候选掩盖")


if __name__ == "__main__":
    unittest.main()
