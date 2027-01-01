"""Run: .venv/Scripts/python -m unittest tests.test_copywriting_style -v"""
import unittest

from app.pipeline.pipeline import narration_style_errors


class NarrationStyleTests(unittest.TestCase):
    def test_action_checklist_is_flagged(self):
        errors = narration_style_errors([{
            "idx": 1,
            "text": "午后蹲下拍透光花瓣，举相机自拍，抛起落花。风车边，出片率拉满。",
        }])
        joined = "；".join(errors)
        self.assertIn("动作流水账", joined)
        self.assertIn("出片率", joined)

    def test_shot_language_is_flagged(self):
        errors = narration_style_errors([{
            "idx": 2,
            "text": "镜头缓慢推近，特写花瓣上的露水。",
        }])
        joined = "；".join(errors)
        self.assertIn("分镜/运营腔词", joined)
        self.assertIn("镜头", joined)

    def test_evocative_narration_passes(self):
        errors = narration_style_errors([
            {"idx": 1, "text": "午后的光薄薄铺在花瓣上，风一过，整片花田轻轻晃了一下。"},
            {"idx": 2, "text": "把包背轻一点，沿着花径慢慢走，颜色会自己找上来。"},
            {"idx": 3, "text": "灵隐寺的钟声从山门那头传来，杭州的春天也就到了。"},
        ])
        self.assertEqual(errors, [])


if __name__ == "__main__":
    # 1.new出所有继承unittest.TestCase的实例
    # 2.每一个实例执行class中定义的test_开头的函数
    # 3.用预设的输入参数输入给测试函数 把得到的结果和我们理想正确的答案做一个逻辑对比运算来判断函数是否成功了
    unittest.main()