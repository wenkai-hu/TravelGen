# -*- coding: utf-8 -*-
"""图库（RAG）替代千帆后，实景检索与旁白/ VLM 的回归测试。

覆盖：
- 纯图库模式下的空镜头点名 + 不再误导向「千帆」；
- 纯图库模式不再为 search_queries 白花一轮 LLM（search_queries 只服务于千帆搜图）；
- VLM 对 ConnectionResetError（RemoteDisconnected 父类）这类瞬断的重试；
- 旁白超「字/秒」预算时的确定性裁剪兜底。
"""
import asyncio
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

BACKEND = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if BACKEND not in sys.path:
    sys.path.insert(0, BACKEND)

from app.domain import project as P  # noqa: E402
from app.pipeline import pipeline as pl  # noqa: E402
from app.pipeline import vlm_client  # noqa: E402
from app.services import workflow  # noqa: E402


class TrimBudgetTests(unittest.TestCase):
    def test_trim_over_budget_stops_at_sentence_boundary(self):
        # budget = int(5 * 3.5) = 17 字
        paras = [{"idx": 1, "duration_s": 5,
                  "text": "一二三四五六七八九十。后面的超长内容都要被裁掉。"}]
        out = pl._trim_paragraphs_to_budget(paras, "中文")
        self.assertLessEqual(len(out[0]["text"]), 17)
        self.assertTrue(out[0]["text"].endswith("。"))

    def test_short_paragraph_untouched(self):
        paras = [{"idx": 1, "duration_s": 5, "text": "短句"}]
        out = pl._trim_paragraphs_to_budget(paras, "中文")
        self.assertEqual(out[0]["text"], "短句")

    def test_non_chinese_untouched(self):
        paras = [{"idx": 1, "duration_s": 1, "text": "a very long english narration"}]
        out = pl._trim_paragraphs_to_budget(paras, "英语")
        self.assertEqual(out, paras)


class _FakeResp:
    def __init__(self, payload: bytes):
        self._data = payload

    def read(self):
        return self._data

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class VlmRetryTests(unittest.TestCase):
    def _fake_response(self, analysis=None):
        content = json.dumps(analysis or {"summary": "ok"}, ensure_ascii=False)
        payload = json.dumps({"choices": [{"message": {"content": content}}],
                              "usage": {}}).encode("utf-8")
        return _FakeResp(payload)

    def _tmp_image(self):
        f = tempfile.NamedTemporaryFile(suffix=".jpg", delete=False)
        f.write(b"fake-image-bytes")
        f.close()
        return f.name

    def test_retries_on_connection_reset_then_succeeds(self):
        path = self._tmp_image()
        try:
            with mock.patch.object(vlm_client, "_data_uri",
                                   return_value="data:image/jpeg;base64,xx"), \
                    mock.patch.object(vlm_client.urllib.request, "urlopen") as urlopen:
                urlopen.side_effect = [ConnectionResetError("Connection reset by peer"),
                                       self._fake_response()]
                result = vlm_client.analyze_image(
                    {"model": "vlm", "api_key": "k", "base_url": "https://vlm.test/v1"}, path)
            self.assertEqual(result["analysis"]["summary"], "ok")
            self.assertEqual(urlopen.call_count, 2)
        finally:
            os.unlink(path)

    def test_raises_after_three_connection_resets(self):
        path = self._tmp_image()
        try:
            with mock.patch.object(vlm_client, "_data_uri",
                                   return_value="data:image/jpeg;base64,xx"), \
                    mock.patch.object(vlm_client.urllib.request, "urlopen") as urlopen:
                urlopen.side_effect = ConnectionResetError("reset")
                with self.assertRaises(RuntimeError):
                    vlm_client.analyze_image(
                        {"model": "vlm", "api_key": "k", "base_url": "https://vlm.test/v1"}, path)
            self.assertEqual(urlopen.call_count, 3)
        finally:
            os.unlink(path)


class ReferenceSearchRagOnlyTests(unittest.IsolatedAsyncioTestCase):
    class _Storage:
        def __init__(self, images=None):
            self._images = images or []

        def images_for_retrieval(self, username):
            return self._images

    def _project(self, pid, shots):
        p = P.Project(pid, {"city": "绍兴", "location": "沈园", "theme": "沈园",
                            "duration_s": 15, "assets": []}, username="tester")
        p.planning = {"shot_wishlist": shots}
        p.dump = lambda: None  # 不落盘
        return p

    async def _run(self, project, recommended, regen_counter=None):
        old_storage = P.STORAGE
        old_isc = workflow.model_client.load_image_search_config
        old_rec = workflow.image_index.recommend_images
        old_regen = workflow.reference_search.regenerate_shot_queries
        P.STORAGE = self._Storage([{"available": True, "id": "img_1"}])
        workflow.model_client.load_image_search_config = lambda: None  # 无千帆 → 纯图库
        workflow.image_index.recommend_images = lambda *a, **k: recommended
        if regen_counter is not None:
            def _regen(*a, **k):
                regen_counter[0] += 1
                return ["x"]
            workflow.reference_search.regenerate_shot_queries = _regen
        note = {}
        try:
            await workflow._run_reference_search(project, note)
        finally:
            P.STORAGE = old_storage
            workflow.model_client.load_image_search_config = old_isc
            workflow.image_index.recommend_images = old_rec
            workflow.reference_search.regenerate_shot_queries = old_regen
        return note

    async def test_no_candidates_has_non_qianfan_message(self):
        p = self._project("p_rag_a", [
            {"shot_index": 1, "subject": "园景", "shot_size": "全景", "time_of_day": "清晨"},
        ])
        await self._run(p, [])
        self.assertEqual(p.status, "failed")
        self.assertNotIn("千帆", p.message)
        self.assertIn("图库", p.message)

    async def test_partial_rag_reports_empty_shot(self):
        p = self._project("p_rag_b", [
            {"shot_index": 1, "subject": "园景", "shot_size": "全景", "time_of_day": "清晨"},
            {"shot_index": 2, "subject": "亭台", "shot_size": "中景", "time_of_day": "白天"},
        ])
        await self._run(p, [
            {"candidate_id": "rag_1", "image_url": "/assets/library/images/1.jpg",
             "provider": "rag_library", "shot_index": 1, "title": "沈园园景"},
        ])
        self.assertEqual(p.status, "waiting_reference_confirm")
        self.assertIn("镜头 2", p.message)

    async def test_rag_only_does_not_regenerate_search_queries(self):
        """search_queries 只服务于千帆搜图；纯图库模式不该白花一轮 LLM。"""
        counter = [0]
        p = self._project("p_rag_c", [
            {"shot_index": 1, "subject": "园景", "shot_size": "全景", "time_of_day": "清晨"},
        ])
        await self._run(p, [], regen_counter=counter)
        self.assertEqual(counter[0], 0)


if __name__ == "__main__":
    unittest.main()
