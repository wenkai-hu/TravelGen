"""文案生成「只写第一段」的补段兜底。

线上真实事故（2026-12-06 00:24，agent 与工作台共用这条管线）：模型偶尔只输出大纲的
第一段（【0-7s】一句话），3 次重试都是残稿，整条文案生成被判失败，项目卡在 failed。
现在先按缺失的大纲段落逐段补写，补不齐才报错。
Run: .venv/Scripts/python -m unittest tests.test_copywriting_repair -v
"""
import asyncio
import unittest
from unittest.mock import patch

from app.domain import project as P
from app.pipeline import model_client, pipeline

OUTLINE = [
    {"section": "视觉吸引", "title": "一岛藏在水上", "content": "只能乘船抵达", "duration_s": 7},
    {"section": "核心景观", "title": "弹指楼", "content": "千顷蒹葭铺开", "duration_s": 8},
    {"section": "文化特色", "title": "词人祠堂", "content": "一千零四十四位词人", "duration_s": 8},
    {"section": "收尾落点", "title": "听芦", "content": "入冬芦花如约", "duration_s": 7},
]

GOOD_TEXT = (
    "【0-7s】想上秋雪庵，先上船。芦花落水，水路成雪。\n"
    "【7-15s】登上弹指楼，千顷蒹葭铺开，风一动，白缓缓移向天边。\n"
    "【15-23s】南宋始建的小庵，后来增设词人祠堂，一千零四十四位名字。\n"
    "【23-30s】入冬，芦花如约。别急着拍照，先听，这就是江南。\n"
    "**备选标题：**\n1.《船到秋雪庵》\n**传播话题标签：**\n#秋雪庵 #西溪听芦"
)
SHORT_TEXT = "【0-7s】想上秋雪庵，先上船。芦花落水，水路成雪。"
REPAIR_TEXTS = [
    "【7-15s】登上弹指楼，千顷蒹葭铺开。",
    "【15-23s】南宋始建的小庵，后来增设词人祠堂。",
    "【23-30s】入冬，芦花如约。别急着拍照，先听。",
]


class CopywritingRepairTests(unittest.TestCase):
    def setUp(self):
        self.runner = pipeline.PipelineRunner()
        # 不连真模型：给一个假 provider，真正的调用被 patch 掉
        self.runner.kimi = {"name": "fake", "model": "fake",
                            "base_url": "http://127.0.0.1:1", "api_key": "x", "temperature": 1}
        self.project = P.Project("p_cw_repair", {
            "city": "杭州", "location": "秋雪庵", "theme": "秋雪庵的芦花",
            "duration_s": 30, "style": "大气唯美", "audience": "18-35岁年轻游客",
            "language": "中文", "description": "素材依据：秋雪庵位于西溪湿地",
        }, username="alice")
        self.project.planning = {"outline": [dict(item) for item in OUTLINE],
                                 "visual_style_bible": {}, "shot_wishlist": []}
        self.project.visual_profile = {}

    def generate(self, responses):
        """按顺序喂模型回复；返回 (异常, 实际发出过几次模型调用)。"""
        queue = list(responses)
        seen = []

        def fake_call(_provider, _messages, temperature=None, **_kwargs):
            if not queue:
                raise AssertionError("模型调用次数超出预期")
            text = queue.pop(0)
            seen.append(text)
            return text

        with patch.object(pipeline, "knowledge_text", return_value=""), \
                patch.object(pipeline, "grounding_facts", return_value={
                    "text": "", "has_facts": False, "kb_names": [], "web_used": False}), \
                patch.object(model_client, "call_model", side_effect=fake_call):
            error = None
            try:
                asyncio.run(self.runner.generate_copywriting(self.project))
            except RuntimeError as exc:
                error = exc
        return error, len(seen)

    def paragraphs(self):
        return self.project.copywriting["paragraphs"]

    def test_complete_output_needs_no_repair(self):
        error, calls = self.generate([GOOD_TEXT])
        self.assertIsNone(error)
        self.assertEqual(calls, 1)
        self.assertEqual(len(self.paragraphs()), 4)
        self.assertEqual([p["duration_s"] for p in self.paragraphs()], [7, 8, 8, 7])
        self.assertEqual(self.paragraphs()[0]["text"][:5], "想上秋雪庵")
        self.assertEqual(len(self.project.script.get("lines") or []), 4)

    def test_short_output_is_filled_section_by_section(self):
        """3 次都只写第一段 → 按大纲补第 2/3/4 段，补完是完整 30 秒时间轴。"""
        error, calls = self.generate([SHORT_TEXT, SHORT_TEXT, SHORT_TEXT, *REPAIR_TEXTS])
        self.assertIsNone(error)
        self.assertEqual(calls, 6)  # 3 次主生成 + 3 次补段
        self.assertEqual(len(self.paragraphs()), 4)
        self.assertEqual([p["idx"] for p in self.paragraphs()], [1, 2, 3, 4])
        self.assertEqual([p["duration_s"] for p in self.paragraphs()], [7, 8, 8, 7])
        self.assertEqual(sum(p["duration_s"] for p in self.paragraphs()), 30)
        self.assertIn("弹指楼", self.paragraphs()[1]["text"])
        self.assertIn("词人祠堂", self.paragraphs()[2]["text"])

    def test_repair_failure_still_raises(self):
        """补段也拿不到正文时仍然报错，不能放行时长对不上的文案。"""
        error, calls = self.generate([SHORT_TEXT, SHORT_TEXT, SHORT_TEXT,
                                      "（无内容）", "（无内容）", "（无内容）"])
        self.assertIsNotNone(error)
        self.assertIn("文案分段与内容大纲对不上", str(error))
        self.assertEqual(calls, 4)  # 3 次主生成 + 第 1 段补写失败即停

    def test_partial_output_fills_only_the_tail(self):
        """写了两段的情形：只补第 3/4 段，前两段原样保留。"""
        two = "【0-7s】先上船，芦花落水成雪。\n【7-15s】登上弹指楼，千顷蒹葭铺开。"
        error, calls = self.generate([two, two, two, *REPAIR_TEXTS[1:]])
        self.assertIsNone(error)
        self.assertEqual(calls, 5)
        self.assertEqual(len(self.paragraphs()), 4)
        self.assertEqual([p["duration_s"] for p in self.paragraphs()], [7, 8, 8, 7])


if __name__ == "__main__":
    unittest.main()
