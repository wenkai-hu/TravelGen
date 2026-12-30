# -*- coding: utf-8 -*-
"""视频模型三档位测试（unittest，不联网、不调用真实模型）。

背景：2026-12-03 起视频模型拆成三档，各自对应一个 provider：
    seedance-2.5 → seedance_25（方舟 Agent Plan，/api/plan/v3，doubao-seedance-2-5，支持 1080p）
    seedance-2.0 → seedance   （通用 API /api/v3，doubao-seedance-2-0-fast，最高 720p）
    h3           → h3         （自建 MiniMax H3，最高 720p）

之前三者共用同一个 `seedance` provider，所以界面选「Seedance 2.5」实际跑的是 2.0-fast。
这里锁住「档位 → provider」的映射、2.5 缺 Key 时的回退，以及分辨率校验。
"""
import os
import sys
import unittest
from unittest import mock

BACKEND = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if BACKEND not in sys.path:
    sys.path.insert(0, BACKEND)

from app.pipeline import ark_client, model_client, pipeline  # noqa: E402
from app.services import workflow  # noqa: E402

PROVIDERS = {
    "seedance_25": {
        "name": "seedance_25",
        "base_url": "https://ark.cn-beijing.volces.com/api/plan/v3",
        "model": "doubao-seedance-2-5-260628",
        "resolutions": ["480p", "720p", "1080p"],
    },
    "seedance": {
        "name": "seedance",
        "base_url": "https://ark.cn-beijing.volces.com/api/v3",
        "model": "doubao-seedance-2-0-fast-260128",
        "resolutions": ["480p", "720p"],
    },
    "h3": {
        "name": "h3",
        "model": "MiniMax-H3-Base-FL2VA",
        "resolutions": ["480p", "720p"],
    },
}


def _fake_load(name):
    return PROVIDERS.get(name)


class LoadVideoConfigTests(unittest.TestCase):
    """model_client.load_video_config：档位 → provider。"""

    def test_maps_each_tier_to_its_own_provider(self):
        with mock.patch.object(model_client, "load_provider", side_effect=_fake_load):
            self.assertEqual(model_client.load_video_config("seedance-2.5")["name"], "seedance_25")
            self.assertEqual(model_client.load_video_config("seedance-2.0")["name"], "seedance")
            self.assertEqual(model_client.load_video_config("h3")["name"], "h3")

    def test_25_uses_agent_plan_base_url(self):
        """2.5 必须走 /api/plan/v3；用通用 /api/v3 会 401。"""
        with mock.patch.object(model_client, "load_provider", side_effect=_fake_load):
            provider = model_client.load_video_config("seedance-2.5")
        self.assertIn("/api/plan/v3", provider["base_url"])

    def test_falls_back_to_20_when_25_not_configured(self):
        def no_25(name):
            return None if name == "seedance_25" else PROVIDERS.get(name)

        with mock.patch.object(model_client, "load_provider", side_effect=no_25):
            self.assertEqual(model_client.load_video_config("seedance-2.5")["name"], "seedance")
            self.assertEqual(model_client.load_video_config("")["name"], "seedance")

    def test_unknown_or_empty_prefers_25(self):
        with mock.patch.object(model_client, "load_provider", side_effect=_fake_load):
            self.assertEqual(model_client.load_video_config("")["name"], "seedance_25")
            self.assertEqual(model_client.load_video_config(None)["name"], "seedance_25")
            self.assertEqual(model_client.load_video_config("bogus")["name"], "seedance_25")


class PipelineDispatcherTests(unittest.TestCase):
    """PipelineRunner._video_provider：按项目 request.video_model 选 provider。"""

    def _runner(self):
        with mock.patch.object(model_client, "load_config", return_value={"name": "kimi"}), \
             mock.patch.object(model_client, "load_seedance_25_config",
                               return_value=PROVIDERS["seedance_25"]), \
             mock.patch.object(model_client, "load_seedance_config",
                               return_value=PROVIDERS["seedance"]), \
             mock.patch.object(model_client, "load_h3_config",
                               return_value=PROVIDERS["h3"]):
            return pipeline.PipelineRunner()

    @staticmethod
    def _source(video_model):
        return mock.Mock(request={"video_model": video_model})

    def test_dispatch_by_tier(self):
        runner = self._runner()
        self.assertEqual(runner._video_provider(self._source("seedance-2.5"))["name"], "seedance_25")
        self.assertEqual(runner._video_provider(self._source("seedance-2.0"))["name"], "seedance")
        self.assertEqual(runner._video_provider(self._source("h3"))["name"], "h3")

    def test_25_falls_back_to_20_when_missing(self):
        runner = self._runner()
        runner.seedance_25 = None
        self.assertEqual(runner._video_provider(self._source("seedance-2.5"))["name"], "seedance")

    def test_legacy_source_without_request_uses_25(self):
        runner = self._runner()
        source = mock.Mock(spec=["request"])
        source.request = None
        self.assertEqual(runner._video_provider(source)["name"], "seedance_25")


class ResolutionTierTests(unittest.TestCase):
    """分辨率上限：2.5 支持 1080p，2.0-fast / H3 最高 720p。"""

    def test_supported_resolutions_per_tier(self):
        self.assertIn("1080p", ark_client.supported_resolutions(PROVIDERS["seedance_25"]))
        self.assertNotIn("1080p", ark_client.supported_resolutions(PROVIDERS["seedance"]))
        self.assertNotIn("1080p", ark_client.supported_resolutions(PROVIDERS["h3"]))

    def test_clamp_downgrades_1080p_on_20fast(self):
        resolution, downgraded = ark_client.clamp_resolution(PROVIDERS["seedance"], "1080p")
        self.assertEqual(resolution, "720p")
        self.assertTrue(downgraded)

    def test_clamp_keeps_1080p_on_25(self):
        resolution, downgraded = ark_client.clamp_resolution(PROVIDERS["seedance_25"], "1080p")
        self.assertEqual(resolution, "1080p")
        self.assertFalse(downgraded)


class ResolutionAlignmentTests(unittest.TestCase):
    """建项目时的分辨率收敛：界面统一给 720p/1080p，做不到的自动降档而不是拦截。"""

    def _align(self, video_model, resolution):
        with mock.patch.object(model_client, "load_provider", side_effect=_fake_load):
            return workflow._align_video_resolution(video_model, resolution)

    def test_25_keeps_1080p(self):
        effective, note = self._align("seedance-2.5", "1080p")
        self.assertEqual(effective, "1080p")
        self.assertEqual(note, "", "2.5 支持 1080p，不应有降档提示")

    def test_2_0_fast_clamps_1080p_to_720p(self):
        effective, note = self._align("seedance-2.0", "1080p")
        self.assertEqual(effective, "720p")
        self.assertIn("Seedance 2.0-fast", note)
        self.assertIn("720p", note)

    def test_h3_clamps_1080p_to_720p(self):
        effective, note = self._align("h3", "1080p")
        self.assertEqual(effective, "720p")
        self.assertIn("MiniMax H3", note)

    def test_720p_is_never_downgraded(self):
        for model in ("seedance-2.5", "seedance-2.0", "h3"):
            effective, note = self._align(model, "720p")
            self.assertEqual(effective, "720p")
            self.assertEqual(note, "")


if __name__ == "__main__":
    unittest.main()
