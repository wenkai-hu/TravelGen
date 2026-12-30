# -*- coding: utf-8 -*-
"""文案「写全」校验回归测试（unittest，不联网、不调用真实模型）。

真实事故（2026-12-05）：模型只输出了第一段旁白（【0-4s】一句话），
解析成功、每段都没超字数，于是校验全过 —— 结果 30 秒的视频只有 4 秒旁白，
文案卡、分镜、视频三套时间轴完全对不上。

修复两层：
1. copywriting_coverage_errors：段数要对齐大纲、各段时长合计要对齐目标时长；
2. _copywriting 在重试后仍对不上时直接报错，不再放行「旁白 4 秒 / 视频 30 秒」的错片。
"""
import os
import sys
import unittest
from types import SimpleNamespace
from unittest import mock
from unittest.mock import AsyncMock

BACKEND = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if BACKEND not in sys.path:
    sys.path.insert(0, BACKEND)

from app.pipeline import pipeline  # noqa: E402

OUTLINE_5 = [
    {"section": "引入", "title": "杭州三西", "duration_s": 4, "content": "西湖、西泠、西溪"},
    {"section": "展开", "title": "秋雪庵", "duration_s": 7, "content": "芦花落成一场雪"},
    {"section": "展开", "title": "橹声里", "duration_s": 8, "content": "冷野淡雅"},
    {"section": "高潮", "title": "文人停船", "duration_s": 6, "content": "古迹"},
    {"section": "收尾", "title": "留给西溪", "duration_s": 5, "content": "秋芦飞雪"},
]
# 写残的模型输出：只有第一段
BAD_OUTPUT = "【0-4s】杭州有三西：西湖、西泠、西溪"
# 正常的模型输出：五段齐全（字数都在预算内）
GOOD_OUTPUT = """【0-4s】杭州有三西：西湖、西泠、西溪。
【4-11s】秋雪庵的芦花在水边抽出白穗，风过时整片菖蒲翻成起伏的白。
【11-19s】橹声先安静下来，只剩水被划开的细响，偶尔一声鸟叫。
【19-25s】文人曾在这里停船，秋雪庵与梅竹山庄的古迹仍留在岸边。
【25-30s】杭州的秋天会下一场落在芦苇上的雪，只在秋芦飞雪那几周。"""


class CoverageErrorsTests(unittest.TestCase):
    def test_single_paragraph_against_five_sections_is_rejected(self):
        errors = pipeline.copywriting_coverage_errors(
            [{"idx": 1, "text": "杭州有三西", "duration_s": 4}], OUTLINE_5, 30)
        self.assertTrue(errors, "只写 1 段必须报错")
        self.assertTrue(any("段" in e and "5" in e for e in errors), errors)
        self.assertTrue(any("30" in e for e in errors), "时长合计对不上也要报")

    def test_full_coverage_passes(self):
        paragraphs = [
            {"idx": i + 1, "text": "一句旁白。", "duration_s": s["duration_s"]}
            for i, s in enumerate(OUTLINE_5)
        ]
        self.assertEqual(pipeline.copywriting_coverage_errors(paragraphs, OUTLINE_5, 30), [])

    def test_count_matches_but_total_is_short(self):
        paragraphs = [
            {"idx": i + 1, "text": "一句旁白。", "duration_s": 2}
            for i in range(len(OUTLINE_5))
        ]
        errors = pipeline.copywriting_coverage_errors(paragraphs, OUTLINE_5, 30)
        self.assertTrue(any("时长合计" in e for e in errors), errors)

    def test_without_outline_only_checks_total_duration(self):
        one = [{"idx": 1, "text": "短句。", "duration_s": 4}]
        errors = pipeline.copywriting_coverage_errors(one, None, 30)
        self.assertEqual(len(errors), 1, errors)
        self.assertIn("对不上", errors[0])
        self.assertNotIn("大纲", errors[0], "没有大纲时不该报段数问题")
        self.assertEqual(pipeline.copywriting_coverage_errors(one, None, None), [])

    def test_tolerance_of_one_second(self):
        paragraphs = [
            {"idx": i + 1, "text": "一句旁白。", "duration_s": s["duration_s"]}
            for i, s in enumerate(OUTLINE_5)
        ]
        paragraphs[0]["duration_s"] = 5  # 合计 31s，与 30s 差 1 秒，允许
        self.assertEqual(pipeline.copywriting_coverage_errors(paragraphs, OUTLINE_5, 30), [])


class AlignToOutlineTests(unittest.TestCase):
    def test_durations_taken_from_outline(self):
        cw = {"paragraphs": [
            {"idx": i + 1, "text": "一句旁白。", "duration_s": 1} for i in range(len(OUTLINE_5))
        ]}
        aligned = pipeline.align_copywriting_to_outline(cw, OUTLINE_5)
        self.assertEqual([p["duration_s"] for p in aligned["paragraphs"]],
                         [s["duration_s"] for s in OUTLINE_5])
        self.assertEqual(sum(p["duration_s"] for p in aligned["paragraphs"]), 30)

    def test_mismatched_count_left_untouched(self):
        cw = {"paragraphs": [{"idx": 1, "text": "只有一段。", "duration_s": 4}]}
        aligned = pipeline.align_copywriting_to_outline(cw, OUTLINE_5)
        self.assertEqual(len(aligned["paragraphs"]), 1)
        self.assertEqual(aligned["paragraphs"][0]["duration_s"], 4)


def _task(duration_s=30):
    return SimpleNamespace(
        request={
            "duration_s": duration_s, "language": "中文", "theme": "西溪秋雪",
            "city": "杭州", "location": "西溪湿地秋雪庵", "style": "文艺清新",
            # COPYWRITING_PROMPT 用 **req 填充占位符，缺字段会 KeyError
            "scene_type": "景区推荐", "audience": "18-35岁年轻游客",
            "aspect_ratio": "9:16", "resolution": "1080p",
            "video_model": "seedance-2.5", "description": "", "mode": "story",
        },
        planning={"outline": list(OUTLINE_5), "visual_style_bible": {}},
    )


def _no_grounding():
    return [
        mock.patch.object(pipeline, "knowledge_text", return_value=""),
        mock.patch.object(pipeline, "grounding_facts",
                          new=AsyncMock(return_value={"text": "", "has_facts": False,
                                                      "web_used": False, "kb_names": []})),
    ]


class CopywritingGuardTests(unittest.IsolatedAsyncioTestCase):
    """_copywriting 的端到端保护：写残了要报错，写全了要能用。"""

    async def _run(self, reply: str):
        runner = pipeline.PipelineRunner()
        patches = _no_grounding()
        for patch in patches:
            patch.start()
        try:
            with mock.patch.object(runner, "_ask", new=AsyncMock(return_value=reply)):
                return await runner._copywriting(_task())
        finally:
            for patch in patches:
                patch.stop()

    async def test_under_produced_copywriting_raises(self):
        with self.assertRaises(RuntimeError) as ctx:
            await self._run(BAD_OUTPUT)
        message = str(ctx.exception)
        self.assertIn("对不上", message)
        self.assertIn("重试", message)

    async def test_full_copywriting_is_accepted_with_outline_durations(self):
        cw, _script = await self._run(GOOD_OUTPUT)
        self.assertEqual(len(cw["paragraphs"]), len(OUTLINE_5))
        self.assertEqual([p["duration_s"] for p in cw["paragraphs"]],
                         [s["duration_s"] for s in OUTLINE_5])
        self.assertEqual(sum(p["duration_s"] for p in cw["paragraphs"]), 30)

    async def test_retry_message_mentions_missing_sections(self):
        """第 2 次重试时要把「段数不对」的具体错误回灌给模型。"""
        runner = pipeline.PipelineRunner()
        calls = []

        async def fake_ask(messages):
            calls.append(messages)
            return BAD_OUTPUT

        patches = _no_grounding()
        for patch in patches:
            patch.start()
        try:
            with mock.patch.object(runner, "_ask", new=fake_ask):
                with self.assertRaises(RuntimeError):
                    await runner._copywriting(_task())
        finally:
            for patch in patches:
                patch.stop()

        self.assertGreaterEqual(len(calls), 2, "应至少重试一次")
        retry_note = " ".join(str(m.get("content", "")) for m in calls[1])
        self.assertIn("段", retry_note)


class MarkdownParseTests(unittest.TestCase):
    """时间标记被 Markdown 粗体包裹时也必须切得开。

    线上真实输出（2026-12-06 00:24 那次失败抓到的原文格式）：模型写成
    「**【0-7s】** …」而不是「【0-7s】…」。旧正则的前瞻要求「换行后紧跟 【」，
    遇到「换行 + ** + 【」切不开，4 段并成 1 段、时长只取第一个时间戳的 7s，
    于是校验误报「只分了 1 段 / 合计 7s」——其实旁白是写全的，是解析器把它并了。
    """

    BOLD_OUTPUT = """## 杭州·秋雪庵｜30秒旁白文案

**【0-7s】** 杭州西溪，一座岛藏在水上。船，是唯一的门。

**【7-15s】** 弹指楼外，千顷蒹葭铺成一片白。而城，在几公里外。

**【15-23s】** 南宋始建，明末得名秋雪，祠里供着一千零四十四位词人。

**【23-30s】** 入冬，芦花如约。别急着拍照，先听，这就是江南。

**备选标题：**
1.《船到秋雪庵》
2.《一座要坐船才能抵达的江南》
**传播话题标签：**
#秋雪庵 #西溪听芦
"""

    def test_bold_timestamps_split_into_all_paragraphs(self):
        cw = pipeline._parse_cw(self.BOLD_OUTPUT, 30)
        self.assertEqual(len(cw["paragraphs"]), 4)
        self.assertEqual([p["duration_s"] for p in cw["paragraphs"]], [7, 8, 8, 7])
        self.assertTrue(cw["paragraphs"][1]["text"].startswith("弹指楼外"))
        self.assertNotIn("【", cw["paragraphs"][0]["text"], "正文里不该残留下一段的时间标记")
        self.assertEqual(sum(p["duration_s"] for p in cw["paragraphs"]), 30)
        self.assertEqual(pipeline.copywriting_coverage_errors(
            cw["paragraphs"], [{"duration_s": d} for d in (7, 8, 8, 7)], 30), [])
        self.assertIn("船到秋雪庵", cw["titles"][0])
        self.assertIn("#秋雪庵", cw["hashtags"])

    def test_italic_and_dash_variants_are_tolerated(self):
        text = ("*【0–10s】第一段旁白。\n"
                "**【10-20s】第二段旁白。\n"
                "【 20 — 30 秒 】第三段旁白。")
        cw = pipeline._parse_cw(text, 30)
        self.assertEqual(len(cw["paragraphs"]), 3)
        self.assertEqual([p["duration_s"] for p in cw["paragraphs"]], [10, 10, 10])


if __name__ == "__main__":
    unittest.main()
