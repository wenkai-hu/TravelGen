# -*- coding: utf-8 -*-
"""Agent 解说（_narrate）回归测试。

事故：内容骨架卡明明已经显示 4 段大纲 / 4 个镜头，解说却说
「我这边还没收到那 4 段大纲和 4 个镜头需求，麻烦先发我看看」——
模型把自己当成了提问方，和下方卡片直接矛盾。

修法：解说只允许「交代刚完成的事」，模型输出过长或出现索要材料的措辞时
回退到固定话术。

Run: .venv/Scripts/python -m unittest discover -s backend -p test_agent_narration.py -v
"""
import asyncio
import unittest
from unittest import mock

from app.agent import references, stages


def _provider(chunks):
    """假的流式 provider：把给定的文本块依次吐出来。"""
    async def fake_stream(provider, messages, temperature=None):
        for chunk in chunks:
            yield "content", chunk

    return mock.patch.object(stages.model_client, "call_model_stream", fake_stream)


class NarrationTests(unittest.TestCase):
    def collect(self, coro):
        async def run():
            return [event async for event in coro]

        return asyncio.run(run())

    def test_falls_back_to_demo_text_without_provider(self):
        out = self.collect(stages._narrate(None, "任意提示", "固定话术"))
        self.assertEqual(out, ["固定话术"])

    def test_keeps_short_grounded_narration(self):
        good = "大纲和镜头需求都在下面了，确认后我就按这个去找图。"
        with _provider([good[:10], good[10:]]):
            out = self.collect(stages._narrate(object(), "任意提示", "固定话术"))
        self.assertEqual(out, [good])

    def test_rejects_narration_that_asks_user_for_material(self):
        # 复现事故原话：把自己当提问方
        bad = ("大致三拍：0-8秒用断桥远景起势，8-20秒走近桥面，20-30秒收尾。"
               "你看这个骨架要调吗？我这边还没收到那 4 段大纲和 4 个镜头需求，麻烦先发我看看。")
        with _provider([bad]):
            out = self.collect(stages._narrate(object(), "任意提示", "固定话术"))
        self.assertEqual(out, ["固定话术"])

    def test_rejects_overlong_narration(self):
        long_text = "骨架" * 60  # 120 字，超过一句话的长度上限
        with _provider([long_text]):
            out = self.collect(stages._narrate(object(), "任意提示", "固定话术"))
        self.assertEqual(out, ["固定话术"])

    def test_falls_back_when_stream_raises(self):
        async def boom(provider, messages, temperature=None):
            yield "content", "骨架已"
            raise RuntimeError("网络断了")

        with mock.patch.object(stages.model_client, "call_model_stream", boom):
            out = self.collect(stages._narrate(object(), "任意提示", "固定话术"))
        self.assertEqual(out, ["固定话术"])

    def test_narration_ok_helper(self):
        self.assertTrue(stages.narration_ok("骨架好了，你看一下要不要改。"))
        self.assertFalse(stages.narration_ok(""))
        self.assertFalse(stages.narration_ok("麻烦先发我大纲"))
        self.assertFalse(stages.narration_ok("字" * 200))

    def test_references_reuses_shared_narrate(self):
        """references.py 不再维护第二份解说实现，避免规则漂移。"""
        self.assertIs(references._narrate, stages._narrate)


if __name__ == "__main__":
    unittest.main()
