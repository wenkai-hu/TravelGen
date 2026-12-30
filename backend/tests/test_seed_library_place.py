"""系统预置图库的地名回归测试。

背景：卡片标题读 metadata.place_name，标签读 tags。种子脚本曾漏写 place_name，
于是「标签里明明有 浙江/舟山/东极岛，标题却显示地点未识别」。
Run: .venv/Scripts/python -m unittest tests.test_seed_library_place -v
"""
import unittest

import seed_library_images as seed


class SeedPlaceMetadataTests(unittest.TestCase):
    def test_manifest_attraction_becomes_place_name(self):
        _attraction, place_name, city, _caption, tags, metadata = seed.metadata_for({
            "id": "zhoushan_dongji_001", "attraction": "东极岛", "city": "舟山",
            "province": "浙江", "tags": ["浙江", "舟山", "东极岛"],
            "caption": "东极岛海岛景观",
        })
        self.assertEqual(place_name, "东极岛")
        self.assertEqual(metadata["place_name"], "东极岛")
        self.assertEqual(metadata["place_source"], "manifest")
        self.assertEqual(metadata["city"], "舟山")
        self.assertIn("东极岛", tags)

    def test_without_attraction_place_stays_empty_for_manual_fill(self):
        _attraction, place_name, _city, _caption, _tags, metadata = seed.metadata_for({
            "id": "unknown_001", "tags": ["海岛"],
        })
        self.assertEqual(place_name, "")
        self.assertNotIn("place_name", metadata)

    def test_every_gallery_entry_has_a_place(self):
        manifest = seed.load_jsonl(seed.MANIFEST_PATH)
        self.assertTrue(manifest, "图库清单为空")
        missing = [item.get("id") for item in manifest if not seed.metadata_for(item)[1]]
        self.assertEqual(missing, [], f"这些图缺少地点，卡片会显示地点未识别: {missing}")


if __name__ == "__main__":
    unittest.main()
