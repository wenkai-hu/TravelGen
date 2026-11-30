# -*- coding: utf-8 -*-

import base64
import os
import sys
import tempfile
import unittest
from types import SimpleNamespace


BACKEND = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if BACKEND not in sys.path:
    sys.path.insert(0, BACKEND)

from app.pipeline import model_client, reference_search, visual_rag  # noqa: E402


ONE_PIXEL_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
)


class ProviderConfigTests(unittest.TestCase):
    def test_shared_credential_provider(self):
        config = {"providers": [
            {"name": "seedance", "api_key": "secret", "base_url": "https://ark.example"},
            {"name": "vlm", "credential_provider": "seedance", "model": "vision"},
        ]}
        resolved = model_client._resolve_provider(config, config["providers"][1])
        self.assertEqual(resolved["api_key"], "secret")
        self.assertNotIn("api_key", config["providers"][1])


class ReferenceSearchTests(unittest.TestCase):
    def test_extract_direct_images_and_deduplicate(self):
        payload = {"references": [
            {"type": "image", "title": "A", "url": "https://source/a",
             "image": {"url": "https://img/a.jpg"}},
            {"type": "image", "title": "A2", "url": "https://source/a2",
             "image": {"url": "https://img/a.jpg"}},
        ]}
        result = reference_search._extract_images(payload, query="杭州 北山街")
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]["image_url"], "https://img/a.jpg")
        self.assertTrue(result[0]["candidate_id"].startswith("ref_"))

    def test_extract_web_extension_fallback(self):
        payload = {"references": [{
            "type": "web",
            "title": "来源页",
            "url": "https://source/page",
            "web_extensions": {"images": [{"url": "https://img/b.png"}]},
        }]}
        result = reference_search._extract_images(payload)
        self.assertEqual(result[0]["source_page_url"], "https://source/page")


class VisualProfileTests(unittest.TestCase):
    def _assets(self):
        return [{
            "asset_id": "ref_001",
            "analysis_status": "completed",
            "observation": {"analysis": {
                "summary": "湖边道路",
                "visible_elements": ["道路、湖面、山体"],
                "spatial_layout": ["道路在湖面前方"],
                "architecture_and_materials": ["沥青道路"],
                "viewpoint": {"camera_position": "地面", "angle": "平视", "shot_size": "中景"},
                "lighting_weather_season": {"time_of_day": "夜晚"},
                "must_keep_candidates": ["道路与湖面的空间关系"],
                "allowed_changes": ["少量行人"],
                "suitable_shots": ["道路平移"],
                "unsupported_or_risky_shots": ["大范围航拍"],
                "uncertain": ["山体名称"],
            }},
        }]

    def test_profile_keeps_evidence_asset_id(self):
        profile = visual_rag.build_visual_profile("杭州", "北山街", self._assets())
        self.assertEqual(profile["reference_asset_ids"], ["ref_001"])
        self.assertEqual(profile["stable_features"][0]["evidence_asset_ids"], ["ref_001"])
        self.assertIn("大范围航拍", profile["unsupported_shots"])

    def test_storyboard_gets_valid_reference_binding(self):
        profile = visual_rag.build_visual_profile("杭州", "北山街", self._assets())
        storyboard = {"scenes": [{"shot_list": [{
            "shot_id": 1,
            "subject": "湖边道路",
            "background": "远处山体",
            "shot_size": "中景",
            "camera": {"type": "地面机位", "movement": "移", "angle": "平拍"},
            "prompt": "夜晚湖边道路平移",
            "reference_asset_ids": ["fake_id"],
        }]}]}
        result = visual_rag.bind_storyboard_references(storyboard, profile)
        shot = result["scenes"][0]["shot_list"][0]
        self.assertEqual(shot["reference_asset_ids"], ["ref_001"])
        self.assertIn(shot["grounding_strength"], {"strong", "medium"})

    def test_compile_shot_uses_actual_image_and_constraints(self):
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "ref.png")
            with open(path, "wb") as f:
                f.write(ONE_PIXEL_PNG)
            project = SimpleNamespace(
                reference_assets=[{"asset_id": "ref_001", "local_path": path}],
                visual_profile={"unsupported_shots": ["大范围航拍"]},
            )
            prompt, images = visual_rag.compile_shot_input(project, {
                "prompt": "湖边道路缓慢前移",
                "reference_asset_ids": ["ref_001"],
                "must_keep": ["道路与湖面的空间关系"],
                "allowed_changes": ["少量行人"],
                "unsupported_or_risky_shots": ["大范围航拍"],
            })
            self.assertEqual(len(images), 1)
            self.assertTrue(images[0].startswith("data:image/png;base64,"))
            self.assertIn("图片1", prompt)
            self.assertIn("大范围航拍", prompt)


    def test_auto_order_allows_same_image_for_multiple_shots(self):
        """同一张参考图可以被多个 Shot 复用，不再要求「每张图全片只能使用一次」。"""
        profile = visual_rag.build_visual_profile("杭州", "北山街", self._assets())
        storyboard = {"scenes": [{"shot_list": [
            {"shot_id": 1, "subject": "湖边道路", "shot_size": "中景",
             "prompt": "夜晚湖边道路平移", "reference_asset_ids": ["ref_001"]},
            {"shot_id": 2, "subject": "湖边道路近景", "shot_size": "近景",
             "prompt": "夜晚湖边道路近景", "reference_asset_ids": ["ref_001"]},
        ]}]}
        result = visual_rag.bind_storyboard_references(
            storyboard, profile, auto_order=True)
        shots = result["scenes"][0]["shot_list"]
        self.assertEqual(shots[0]["reference_asset_ids"], ["ref_001"])
        self.assertEqual(shots[1]["reference_asset_ids"], ["ref_001"])

    def test_user_order_cycles_image_when_fewer_images_than_shots(self):
        """用户按顺序选图、但 Shot 比图多时循环复用，而不是报「参考图不足」。"""
        profile = visual_rag.build_visual_profile("杭州", "北山街", self._assets())
        storyboard = {"scenes": [{"shot_list": [
            {"shot_id": 1, "prompt": "湖边道路 1"},
            {"shot_id": 2, "prompt": "湖边道路 2"},
        ]}]}
        result = visual_rag.bind_storyboard_references(
            storyboard, profile, auto_order=False)
        shots = result["scenes"][0]["shot_list"]
        self.assertEqual(shots[0]["reference_asset_ids"], ["ref_001"])
        self.assertEqual(shots[1]["reference_asset_ids"], ["ref_001"])


if __name__ == "__main__":
    unittest.main()
