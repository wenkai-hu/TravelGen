"""自定义音色被 Seedance 内容/版权策略拒绝时的提示与重试行为。

Run: .venv/Scripts/python -m unittest discover -s backend -p test_voice_policy.py -v
"""
import asyncio
import unittest
from unittest.mock import patch

from app.domain import project as P
from app.pipeline import voice_sample_pipeline
from app.services import workflow

POLICY_DETAIL = (
    "RuntimeError: 查询失败(OutputVideoSensitiveContentDetected.PolicyViolation): "
    "The request failed because the output video may be related to copyright restrictions. "
    "Request id: 0217958846015330000000000000000000ffffac1824bc3532e1"
)


class FakeStorage:
    def save_task(self, data, kind, importing=False):
        return True

    def save_project(self, data, importing=False):
        return True


class VoicePolicyTests(unittest.TestCase):
    def setUp(self):
        self.previous_storage = P.STORAGE
        P.configure_storage(FakeStorage())
        self.previous_seedance = workflow.runner.seedance
        workflow.runner.seedance = object()  # 非 None 即走 Seedance 分支，网络调用全部被 mock
        self.project = P.Project("p_voice_policy", {"theme": "西湖", "duration_s": 20},
                                 username="alice")

    def tearDown(self):
        workflow.runner.seedance = self.previous_seedance
        P.configure_storage(self.previous_storage)
        P.VOICE_TASKS.pop("voice_policy_1", None)

    def test_prompt_avoids_people_and_copyrighted_voices(self):
        prompt = voice_sample_pipeline.build_prompt("温柔的女声")
        self.assertIn("不出现人物", prompt)
        self.assertIn("原创声音", prompt)
        self.assertIn("不使用名人", prompt)
        # 旧提示要求画面里出现一名旁白，容易被内容策略盯上
        self.assertNotIn("背景前的一名旁白", prompt)

    def test_policy_markers_detected_in_english_and_chinese(self):
        self.assertTrue(voice_sample_pipeline.is_policy_error(POLICY_DETAIL))
        self.assertTrue(voice_sample_pipeline.is_policy_error("OutputVideoSensitiveContentDetected"))
        self.assertTrue(voice_sample_pipeline.is_policy_error("输出视频涉嫌版权限制"))
        self.assertFalse(voice_sample_pipeline.is_policy_error("TimeoutError: 等待超过20分钟"))

    def test_failure_message_is_actionable_and_keeps_raw_detail(self):
        self.assertIn("内容/版权策略", workflow._voice_failure_message(POLICY_DETAIL))
        self.assertIn("成年人", workflow._voice_failure_message(POLICY_DETAIL))
        self.assertNotIn("PolicyViolation", workflow._voice_failure_message(POLICY_DETAIL))
        self.assertIn("超时", workflow._voice_failure_message("TimeoutError: 等待超过20分钟"))
        self.assertIn("网络", workflow._voice_failure_message("NetworkError: 连接被重置"))

    def test_failed_voice_task_saves_friendly_error_but_keeps_request_id(self):
        task = P.VoiceTask("voice_policy_1", self.project.project_id,
                           {"description": "小女孩的幼稚可爱的声音"})
        task.result = {"seedance_task_id": "cpt-policy-1"}

        with patch.object(workflow.ark_client, "get_task_safe",
                          return_value=("failed", None, POLICY_DETAIL)):
            asyncio.run(workflow._run_voice_task(self.project, task))

        self.assertEqual(task.status, "failed")
        self.assertIn("内容/版权策略", task.error)
        self.assertIn("成年人", task.error)
        self.assertNotIn("RuntimeError", task.error)
        # 原始报错（含 request id）保留在结果里，供排查/客服定位
        self.assertEqual(task.result["seedance_task_id"], "cpt-policy-1")
        self.assertIn("0217958846015330000000000000000000", task.result["error_detail"])


if __name__ == "__main__":
    unittest.main()
