# -*- coding: utf-8 -*-
"""事实来源聚合（grounding）测试。

背景：工作台主线此前只有旁白文案吃了 16 条本地知识库，内容骨架阶段连知识库都没喂，
等于纯靠模型参数知识。现在：
- 骨架 / 文案都走 grounding.facts_for；
- 本地库命中就用库；
- 库没命中且联网可用就补联网结果；
- 都没有就注入「禁止编造」的硬约束（不能放任自由发挥）。
"""
import asyncio
import os
import sys
import unittest
from unittest import mock

BACKEND = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if BACKEND not in sys.path:
    sys.path.insert(0, BACKEND)

from app.pipeline import grounding, web_search  # noqa: E402

KB_ENTRY = {
    "id": "hz-xihu", "name": "西湖", "city": "杭州", "category": "景区",
    "search_tags": ["西湖", "杭州"],
    "facts": ["中国首批国家重点风景名胜区", "2011 年列入世界文化遗产"],
}

WEB_PAYLOAD = {
    "available": True,
    "query": "杭州 西湖",
    "provider": "豆包搜索 Custom 版",
    "error": "",
    "results": [
        {"title": "西湖边的网红打卡点", "url": "https://example.test/a",
         "snippet": "绿水芙蕖亭旁果壳箱移位，取景更干净。", "source": "方舟联网搜索"},
    ],
}


def _run(coro):
    return asyncio.run(coro)


class FactsForTests(unittest.TestCase):
    def setUp(self):
        web_search._cache.clear()

    def test_kb_hit_uses_local_library_without_web(self):
        with mock.patch.object(grounding.kb, "search", lambda q, k=3: [KB_ENTRY] if q == "西湖" else []), \
                mock.patch.object(web_search, "search") as web:
            facts = _run(grounding.facts_for({"city": "杭州", "location": "西湖"}))
        web.assert_not_called()
        self.assertTrue(facts["has_facts"])
        self.assertIn("世界文化遗产", facts["text"])
        self.assertFalse(facts["web_used"])

    def test_kb_miss_uses_web_results(self):
        with mock.patch.object(grounding.kb, "search", lambda q, k=3: []), \
                mock.patch.object(web_search, "search", lambda q, k=3: WEB_PAYLOAD):
            facts = _run(grounding.facts_for({"city": "杭州", "location": "西湖", "theme": "打卡"}))
        self.assertTrue(facts["has_facts"])
        self.assertTrue(facts["web_used"])
        self.assertIn("绿水芙蕖亭", facts["text"])
        self.assertIn("https://example.test/a", facts["text"])

    def test_no_source_returns_anti_fabrication_rule(self):
        with mock.patch.object(grounding.kb, "search", lambda q, k=3: []), \
                mock.patch.object(web_search, "search",
                                  lambda q, k=3: {"available": False, "results": [],
                                                  "error": "方舟联网搜索未开通"}):
            facts = _run(grounding.facts_for({"city": "绍兴", "location": "沈园"}))
        self.assertFalse(facts["has_facts"])
        self.assertIn("禁止编造", facts["text"])
        self.assertIn("未开通", facts["web_error"])

    def test_web_disabled_by_env_skips_search(self):
        with mock.patch.dict(os.environ, {"TRAVELGEN_DISABLE_WEB_SEARCH": "1"}), \
                mock.patch.object(grounding.kb, "search", lambda q, k=3: []), \
                mock.patch.object(web_search, "search") as web:
            facts = _run(grounding.facts_for({"city": "绍兴", "location": "沈园"}))
        web.assert_not_called()
        self.assertFalse(facts["has_facts"])
        self.assertIn("禁止编造", facts["text"])

    def test_web_exception_does_not_break_generation(self):
        with mock.patch.object(grounding.kb, "search", lambda q, k=3: []), \
                mock.patch.object(web_search, "search",
                                  side_effect=RuntimeError("网络断了")):
            facts = _run(grounding.facts_for({"city": "绍兴", "location": "沈园"}))
        self.assertFalse(facts["has_facts"])
        self.assertIn("网络断了", facts["web_error"])

    def test_empty_request_never_crashes(self):
        with mock.patch.object(grounding.kb, "search", lambda q, k=3: []):
            facts = _run(grounding.facts_for({}))
        self.assertTrue(facts["text"])


class PipelineWiringTests(unittest.TestCase):
    """骨架 / 文案两个阶段都必须把事实块喂给模型。"""

    REQUEST = {
        "city": "杭州", "location": "西湖", "scene_type": "景区推荐",
        "theme": "西湖打卡", "audience": "18-35岁年轻游客", "style": "文艺清新",
        "duration_s": 30, "aspect_ratio": "9:16", "resolution": "1080p",
        "video_model": "seedance-2.5", "description": "", "mode": "story",
        "language": "中文", "assets": [],
    }

    class _Task:
        def __init__(self, request):
            self.request = dict(request)
            self.planning = {"outline": [], "visual_style_bible": {}}
            self.copywriting = {"paragraphs": [], "titles": []}

    def test_planning_prompt_gets_facts(self):
        from app.pipeline.pipeline import PipelineRunner

        captured = {}

        async def fake_ask_json(self, messages):
            captured["prompt"] = messages[-1]["content"]
            return {"outline": [{"section": "开篇", "title": "初见", "content": "x",
                                 "duration_s": 15}],
                    "visual_style_bible": {}, "shot_wishlist": []}, ""

        task = self._Task(self.REQUEST)
        with mock.patch.object(PipelineRunner, "_ask_json", fake_ask_json), \
                mock.patch.object(grounding.kb, "search", lambda q, k=3: []), \
                mock.patch.object(web_search, "search", lambda q, k=3: WEB_PAYLOAD):
            _run(PipelineRunner()._planning(task))
        self.assertIn("事实参考", captured["prompt"])
        self.assertIn("绿水芙蕖亭", captured["prompt"])

    def test_copywriting_knowledge_uses_web_when_kb_empty(self):
        from app.pipeline import pipeline as pl

        captured = {}

        async def fake_ask(self, messages):
            captured["prompt"] = messages[-1]["content"]
            return None  # 只关心提示词内容，不关心返回值

        task = self._Task(self.REQUEST)
        with mock.patch.object(pl.PipelineRunner, "_ask", fake_ask), \
                mock.patch.object(pl, "knowledge_text", lambda req: "（暂无知识库资料）"), \
                mock.patch.object(grounding.kb, "search", lambda q, k=3: []), \
                mock.patch.object(web_search, "search", lambda q, k=3: WEB_PAYLOAD):
            try:
                _run(pl.PipelineRunner()._copywriting(task))
            except Exception:
                pass  # 模型返回 None 会抛错，这里只要提示词
        self.assertIn("联网检索结果", captured["prompt"])
        self.assertIn("绿水芙蕖亭", captured["prompt"])


if __name__ == "__main__":
    unittest.main()
