# -*- coding: utf-8 -*-
"""文案解析回归测试：模型直接返回 JSON 时不能把 JSON 片段塞进正文。

真实事故：文案卡里显示
``【0-7s】 ", "text": "西湖的秋，先醒在苏堤。…" }, { "time": "【7-16s】" …``

Run: .venv/Scripts/python -m unittest discover -s backend -p test_copywriting_parse.py -v
"""
import unittest

from app.domain import project as P
from app.pipeline import pipeline
from app.pipeline import validate as v

# 事故现场的模型输出（数组 + 尾部杂项，本身不是合法 JSON）
RAW_JSON_OUTPUT = '''[
  { "time": "【0-7s】", "text": "西湖的秋，先醒在苏堤。薄雾未散，六桥浮在水上。" },
  { "time": "【7-16s】", "text": "北山街的梧桐叶铺了半条街，风一拐进满觉陇，全是桂花香。" },
  { "time": "【16-25s】", "text": "傍晚，雷峰塔影落进湖里。天色沉下去的那一分钟，湖面是铜金色。" },
  { "time": "【25-30s】", "text": "杭州的秋很短，西湖记得很长。" }
], "alternative_titles": ["《西湖的秋，先醒在苏堤》", "《秋天很短，西湖记得很长》"],
"hashtags": ["#西湖秋色", "#杭州的秋天"]}'''

# 事故后已经写坏的那一段（从真实项目 DB 里读出来的）
CORRUPTED_PARAGRAPH = ('",      "text": "西湖的秋，先醒在苏堤。薄雾未散，六桥浮在水上。"    },'
                       '    {      "time": "【7-16s】",      "text": "北山街的梧桐叶铺了半条街，'
                       '风一拐进满觉陇，全是桂花香。"    },    {      "time": "【16-25s】",'
                       '      "text": "傍晚，雷峰塔影落进湖里。天色沉下去的那一分钟，湖面是铜金色。"    },'
                       '    {      "time": "【25-30s】",      "text": "杭州的秋很短，西湖记得很长。"'
                       '    }  ],  "alternative_titles": [    "《西湖的秋，先醒在苏堤》"  ],'
                       '  "hashtags": [    "#西湖秋色"  ]}')

NORMAL_OUTPUT = """【0-7s】西湖的秋，先醒在苏堤。
【7-16s】北山街的梧桐叶铺了半条街。"""


class ParseJsonCopywritingTests(unittest.TestCase):
    def test_json_output_parsed_into_paragraphs(self):
        cw = pipeline._parse_cw(RAW_JSON_OUTPUT, 30)
        self.assertEqual(len(cw["paragraphs"]), 4)
        self.assertEqual(cw["paragraphs"][0]["text"], "西湖的秋，先醒在苏堤。薄雾未散，六桥浮在水上。")
        self.assertEqual([p["duration_s"] for p in cw["paragraphs"]], [7, 9, 9, 5])
        self.assertEqual(cw["titles"][0], "西湖的秋，先醒在苏堤")
        self.assertEqual(cw["hashtags"], ["#西湖秋色", "#杭州的秋天"])

    def test_json_output_never_leaks_into_body(self):
        cw = pipeline._parse_cw(RAW_JSON_OUTPUT, 30)
        for p in cw["paragraphs"]:
            for noise in ('"text"', '"time"', "alternative_titles", "hashtags", "{", "}"):
                self.assertNotIn(noise, p["text"], f"正文里混进了 JSON 残留：{p['text']}")

    def test_json_without_time_falls_back_to_even_split(self):
        raw = '[{"text": "第一段"}, {"text": "第二段"}]'
        cw = pipeline._parse_cw(raw, 20)
        self.assertEqual([p["duration_s"] for p in cw["paragraphs"]], [10, 10])

    def test_normal_timestamp_format_unchanged(self):
        cw = pipeline._parse_cw(NORMAL_OUTPUT, 16)
        self.assertEqual(len(cw["paragraphs"]), 2)
        self.assertEqual(cw["paragraphs"][0]["text"], "西湖的秋，先醒在苏堤。")
        self.assertEqual(cw["paragraphs"][0]["duration_s"], 7)

    def test_hashtags_not_carrying_json_tail(self):
        cw = pipeline._parse_cw('【0-5s】正文\n#西湖秋色" #杭州的秋天"', 5)
        self.assertEqual(cw["hashtags"], ["#西湖秋色", "#杭州的秋天"])


class CleanCorruptedTextTests(unittest.TestCase):
    def test_cleaner_removes_json_noise(self):
        cleaned = v.clean_copywriting_text(CORRUPTED_PARAGRAPH)
        for noise in ('"text"', '"time"', "},", "{", "}", '"'):
            self.assertNotIn(noise, cleaned)
        self.assertIn("西湖的秋，先醒在苏堤。", cleaned)
        self.assertIn("杭州的秋很短，西湖记得很长。", cleaned)

    def test_cleaner_splits_embedded_timestamps(self):
        cleaned = v.clean_copywriting_text(CORRUPTED_PARAGRAPH)
        # 四段旁白被塞进一段：清洗后应恢复成四行，后续 _parse_cw 才能重新切开
        self.assertEqual(len([line for line in cleaned.splitlines() if line.strip()]), 4)

    def test_cleaning_then_parsing_recovers_paragraphs(self):
        """历史脏数据：清洗 + 重新解析应恢复成 4 段干净旁白。"""
        project = P.Project("p_repair", {"theme": "西湖", "duration_s": 30}, username="alice")
        project.copywriting = {"titles": ["西湖的秋"], "hashtags": ["#西湖秋色"],
                               "paragraphs": [{"idx": 1, "text": CORRUPTED_PARAGRAPH,
                                               "duration_s": 7}]}
        text = project.copywriting_text          # 前端文案卡读的就是这个
        self.assertNotIn('"text"', text)
        cw = pipeline._parse_cw(text, 30)        # 用户点「确认文案」时的解析
        self.assertEqual(len(cw["paragraphs"]), 4)
        self.assertEqual(cw["paragraphs"][3]["text"], "杭州的秋很短，西湖记得很长。")

    def test_clean_text_passes_through_unchanged(self):
        text = "【0-7s】西湖的秋，先醒在苏堤。"
        self.assertEqual(v.clean_copywriting_text(text), text)


if __name__ == "__main__":
    unittest.main()
