# -*- coding: utf-8 -*-
"""Seedance 提交节流回归测试。

事故：4 个镜头一次性背靠背提交，第 2/3/4 个被 Seedance 判「额度或并发超限」，
整批里有 3 个镜头直接失败。

Run: .venv/Scripts/python -m unittest discover -s backend -p test_seedance_submit.py -v
"""
import asyncio
import unittest
from unittest import mock

from app.pipeline import pipeline


class RateLimitClassificationTests(unittest.TestCase):
    def test_detects_seedance_limit_errors(self):
        for err in ("SetLimitExceeded",
                    "提交失败(429): too many requests",
                    "quota exceeded",
                    "concurrent limit reached",
                    "额度不足"):
            self.assertTrue(pipeline._is_rate_limited(err), err)

    def test_sensitive_content_is_not_treated_as_rate_limit(self):
        for err in ("InputImageSensitiveContentDetected",
                    "PolicyViolation: content[2]",
                    "InvalidParameter: duration",
                    "", None):
            self.assertFalse(pipeline._is_rate_limited(err), err)

    def test_permanent_errors_are_not_retried(self):
        self.assertTrue(pipeline._is_permanent_submit_error("PolicyViolation: x"))
        self.assertFalse(pipeline._is_permanent_submit_error("SetLimitExceeded"))


class SubmitThrottleTests(unittest.TestCase):
    def setUp(self):
        # 测试里把间隔缩到毫秒级，别真等 3 秒
        patch = mock.patch.object(pipeline, "SEEDANCE_SUBMIT_GAP_S", 0.02)
        patch.start()
        self.addCleanup(patch.stop)
        patch = mock.patch.object(pipeline, "SEEDANCE_LIMIT_RETRY_DELAYS", (0.01, 0.01))
        patch.start()
        self.addCleanup(patch.stop)

    def test_submissions_are_spaced_out(self):
        """提交之间必须插入间隔 sleep（用 spy 记录，不依赖真实计时，避免机器负载导致抖动）。"""
        sleeps = []
        real_sleep = asyncio.sleep

        async def spy_sleep(delay, *args, **kwargs):
            sleeps.append(delay)
            return await real_sleep(0)

        submits = []

        async def submit_for(item):
            submits.append(item)
            return f"tid-{item}", None

        async def run():
            return await pipeline._submit_sequentially([1, 2, 3, 4], submit_for)

        with mock.patch.object(pipeline.asyncio, "sleep", spy_sleep):
            results = asyncio.run(run())

        self.assertEqual(results, [("tid-1", None), ("tid-2", None),
                                   ("tid-3", None), ("tid-4", None)])
        self.assertEqual(submits, [1, 2, 3, 4], "提交必须串行、且保持顺序")
        self.assertEqual(sleeps.count(pipeline.SEEDANCE_SUBMIT_GAP_S), 3,
                         f"4 次提交之间应有 3 个间隔，实际 sleeps={sleeps}")

    def test_rate_limited_submission_is_retried(self):
        calls = {"n": 0}

        async def submit_for(_item):
            calls["n"] += 1
            if calls["n"] == 1:
                return None, "SetLimitExceeded"
            return "tid-ok", None

        async def run():
            return await pipeline._submit_sequentially([1], submit_for)

        results = asyncio.run(run())
        self.assertEqual(results, [("tid-ok", None)])
        self.assertEqual(calls["n"], 2, "限流后应重试一次")

    def test_permanent_error_fails_fast_without_retry(self):
        calls = {"n": 0}

        async def submit_for(_item):
            calls["n"] += 1
            return None, "PolicyViolation: content[1]"

        async def run():
            return await pipeline._submit_sequentially([1, 2], submit_for)

        results = asyncio.run(run())
        self.assertEqual(calls["n"], 2, "审核类拒绝每个只提交一次，不重试")
        self.assertTrue(all(err and "PolicyViolation" in err for _tid, err in results))

    def test_gives_up_after_retries_exhausted(self):
        calls = {"n": 0}

        async def submit_for(_item):
            calls["n"] += 1
            return None, "SetLimitExceeded"

        async def run():
            return await pipeline._submit_sequentially([1], submit_for)

        results = asyncio.run(run())
        # 1 次原始提交 + 2 次退避重试
        self.assertEqual(calls["n"], 3)
        self.assertEqual(results, [(None, "SetLimitExceeded")])


class AccountPausedTests(unittest.TestCase):
    # 真实事故原文（账号 2110051304，doubao-seedance-2-5）
    PAUSED = ("查询失败(SetLimitExceeded): Your account [2110051304] has reached the set usage "
              "limit for the [doubao-seedance-2-5] model, and the model service has been paused. "
              "To continue using this model, please visit the Model Activation page to adjust or "
              "close the \"Safe Experience Mode\".")

    def test_detects_account_paused(self):
        self.assertTrue(pipeline._is_account_paused(self.PAUSED))
        self.assertTrue(pipeline._is_account_paused("模型服务已暂停"))

    def test_concurrency_limit_is_not_account_paused(self):
        self.assertFalse(pipeline._is_account_paused("SetLimitExceeded: too many concurrent tasks"))
        self.assertFalse(pipeline._is_account_paused(None))

    def test_paused_message_tells_user_where_to_fix(self):
        message = pipeline._account_paused_message(self.PAUSED)
        self.assertIn("火山方舟", message)
        self.assertIn("安全体验模式", message)

    def test_paused_submission_is_not_retried(self):
        """账号被暂停时重试一定失败：不能退避重试浪费请求。"""
        calls = {"n": 0}

        async def submit_for(_item):
            calls["n"] += 1
            return None, self.PAUSED

        with mock.patch.object(pipeline, "SEEDANCE_LIMIT_RETRY_DELAYS", (0.01, 0.01, 0.01)):
            results = asyncio.run(pipeline._submit_sequentially([1], submit_for))

        self.assertEqual(calls["n"], 1, "账号暂停不应重试")
        self.assertIn("火山方舟", results[0][1])


if __name__ == "__main__":
    unittest.main()
