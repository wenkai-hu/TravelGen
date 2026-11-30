# -*- coding: utf-8 -*-
"""豆包搜索（Search Infinity）文字信息搜索接入测试。

硬约束（用户明确要求）：**图片搜索走千帆，文字信息搜索走豆包**。
本文件只测文字信息搜索（文搜文）；NoQianfanTests 锁死「信息搜索不碰千帆」这条约束。
"""
import os
import sys
import unittest
from unittest import mock

BACKEND = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if BACKEND not in sys.path:
    sys.path.insert(0, BACKEND)

from app.agent import tools  # noqa: E402
from app.pipeline import model_client, web_search  # noqa: E402

WEB_RESULT = {
    "WebResults": [
        {"Id": "1", "Title": "西湖边的网红打卡点", "SiteName": "微博",
         "Url": "https://example.test/a",
         "Snippet": "短片段", "Summary": "绿水芙蕖亭旁果壳箱移位，取景更干净。",
         "Content": "长正文", "PublishTime": "2026-11-28 14:11:10",
         "AuthInfoDes": "正常权威", "AuthInfoLevel": 2},
        {"Id": "2", "Title": "岳庙管理处动态", "SiteName": "杭州政府",
         "Url": "https://example.test/b",
         "Snippet": "", "Summary": "对果壳箱进行了移位调整。", "Content": ""},
    ],
}


class ParseTests(unittest.TestCase):
    def test_web_results_prefer_summary_then_content_then_snippet(self):
        items = web_search._web_results(WEB_RESULT)
        self.assertEqual(len(items), 2)
        self.assertEqual(items[0]["snippet"], "绿水芙蕖亭旁果壳箱移位，取景更干净。")
        self.assertEqual(items[0]["source"], "微博")
        self.assertEqual(items[0]["date"], "2026-11-28 14:11:10")
        self.assertEqual(items[1]["snippet"], "对果壳箱进行了移位调整。")

    def test_web_results_skip_empty(self):
        self.assertEqual(web_search._web_results({"WebResults": [
            {"Title": "", "Summary": "", "Snippet": "", "Url": ""}]}), [])


class FriendlyErrorTests(unittest.TestCase):
    def test_known_code_translated(self):
        self.assertEqual(web_search._friendly_error(None, "10406", "x"),
                         "免费搜索额度已用尽（可在控制台开通付费）")
        self.assertEqual(web_search._friendly_error(None, "10401", "x"), "无效的搜索 API Key")
        self.assertEqual(web_search._friendly_error(None, "10403", "x"), "账号未开通搜索服务")

    def test_unknown_code_and_http(self):
        self.assertIn("99999", web_search._friendly_error(None, "99999", "boom"))
        self.assertIn("无效", web_search._friendly_error(401, "", "invalid api key"))


class SearchTests(unittest.TestCase):
    def tearDown(self):
        web_search._cache.clear()

    def test_web_search_success(self):
        with mock.patch.object(web_search, "_request", return_value=WEB_RESULT):
            payload = web_search.search("杭州西湖 绿水芙蓉亭", 3)
        self.assertTrue(payload["available"])
        self.assertEqual(payload["provider"], "doubao_search")
        self.assertEqual(len(payload["results"]), 2)

    def test_web_search_caches(self):
        calls = {"n": 0}

        def fake_request(*a, **k):
            calls["n"] += 1
            return WEB_RESULT

        with mock.patch.object(web_search, "_request", fake_request):
            web_search.search("西湖", 3)
            web_search.search("西湖", 3)
        self.assertEqual(calls["n"], 1, "同一查询第二次应命中缓存")

    def test_web_search_disabled(self):
        with mock.patch.dict(os.environ, {"TRAVELGEN_DISABLE_WEB_SEARCH": "1"}), \
                mock.patch.object(web_search, "_request") as req:
            payload = web_search.search("西湖")
        req.assert_not_called()
        self.assertFalse(payload["available"])
        self.assertIn("关闭", payload["error"])

    def test_web_search_error_is_graceful(self):
        with mock.patch.object(web_search, "_request",
                               side_effect=RuntimeError("免费搜索额度已用尽")):
            payload = web_search.search("西湖")
        self.assertFalse(payload["available"])
        self.assertIn("额度", payload["error"])


class NoQianfanTests(unittest.TestCase):
    """文字信息搜索不许碰千帆：只加载 doubao_search，不加载千帆 provider。"""

    def test_web_search_uses_doubao_provider_only(self):
        with mock.patch.object(model_client, "load_image_search_config",
                               side_effect=AssertionError("不应加载千帆")) as qianfan, \
                mock.patch.object(model_client, "load_doubao_search_config",
                                  return_value={"base_url": "https://open.feedcoopapi.com/search_api/web_search",
                                                "api_key": "k"}):
            with mock.patch.object(web_search, "_request", return_value=WEB_RESULT):
                web_search.search("西湖")
        qianfan.assert_not_called()


class ToolExecutorTests(unittest.TestCase):
    def test_web_search_tool_returns_results(self):
        with mock.patch.object(web_search, "_request", return_value=WEB_RESULT):
            result, ok = tools.execute_tool("web_search", {"query": "西湖 绿水芙蓉亭"})
        self.assertTrue(ok)
        self.assertEqual(len(result["results"]), 2)
        self.assertIn("联网命中 2 条", tools.summarize_tool("web_search", result, ok))

    def test_web_search_tool_reports_failure(self):
        with mock.patch.object(web_search, "_request",
                               side_effect=RuntimeError("免费搜索额度已用尽")):
            result, ok = tools.execute_tool("web_search", {"query": "西湖"})
        self.assertFalse(ok)
        self.assertIn("额度", result["error"])
        self.assertIn("额度", tools.summarize_tool("web_search", result, ok))


if __name__ == "__main__":
    unittest.main()
