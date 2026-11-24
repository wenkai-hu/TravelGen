"""Run: .venv/Scripts/python -m unittest discover -s backend -p test_shot_reference.py -v"""
import asyncio
import base64
import io
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi import HTTPException
from sqlalchemy import create_engine, event
from sqlalchemy.orm import Session
from starlette.datastructures import UploadFile

from app.core import config
from app.db import Base, Library, User
from app.domain import project as P
from app.api.routes import storyboard as storyboard_api
from app.pipeline import visual_rag

ONE_PIXEL_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
)
ANALYSIS = {
    "summary": "湿地栈道与芦苇",
    "visible_elements": ["栈道", "芦苇", "水面"],
    "spatial_layout": ["栈道在水面之上"],
    "architecture_and_materials": ["木质栈道"],
    "viewpoint": {"camera_position": "地面", "angle": "平视", "shot_size": "全景"},
    "lighting_weather_season": {"time_of_day": "午后"},
    "must_keep_candidates": ["木质栈道的走向"],
    "allowed_changes": ["少量行人"],
    "suitable_shots": ["沿栈道前移"],
    "unsupported_or_risky_shots": ["高空俯瞰"],
    "uncertain": [],
}


def old_asset():
    return {
        "asset_id": "ref_old", "analysis_status": "completed",
        "cached_url": "/assets/references/p_ref/ref_old.jpg",
        "local_path": "/tmp/ref_old.jpg", "title": "旧图",
        "observation": {"analysis": {**ANALYSIS, "summary": "旧参考图",
                                      "must_keep_candidates": ["旧地标"]}},
    }


class ShotReferenceUploadTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.root = Path(self.tmp.name)
        self.asset_root = Path(tempfile.mkdtemp(dir=config.ASSET_ROOT,
                                                prefix="test_shot_ref_"))
        self.engine = create_engine("sqlite://")

        @event.listens_for(self.engine, "connect")
        def enable_fk(connection, _):
            connection.execute("PRAGMA foreign_keys=ON")

        Base.metadata.create_all(self.engine)
        with Session(self.engine) as db, db.begin():
            db.add(User(username="alice", password_hash="test"))
        self.storage = Library(self.engine, self.asset_root)
        self.previous_storage = P.STORAGE
        P.configure_storage(self.storage)
        self.previous_ref_root = visual_rag.REFERENCE_ROOT
        visual_rag.REFERENCE_ROOT = str(self.asset_root / "references")

        self.project = P.Project("p_ref", {"city": "杭州", "location": "西溪湿地",
                                           "duration_s": 10}, username="alice")
        self.project.status = "waiting_storyboard_confirm"
        self.project.reference_assets = [old_asset()]
        self.project.visual_profile = visual_rag.build_visual_profile(
            "杭州", "西溪湿地", self.project.reference_assets)
        self.project.storyboard = {
            "storyboard_version": 4,
            "scenes": [{"shot_list": [{
                "shot_id": 1, "segment_id": "seg_1",
                "prompt": "清晨的湿地栈道", "narration": "沿栈道慢行",
                "duration_s": 10, "reference_asset_ids": ["ref_old"],
            }]}],
            "segments": [{"segment_id": "seg_1", "shot_ids": [1],
                          "duration_ms": 10000, "status": "completed"}],
        }
        P.PROJECTS[self.project.project_id] = self.project
        self.project.dump()

    def tearDown(self):
        P.configure_storage(self.previous_storage)
        visual_rag.REFERENCE_ROOT = self.previous_ref_root
        P.PROJECTS.pop("p_ref", None)
        self.engine.dispose()
        shutil.rmtree(self.asset_root, ignore_errors=True)
        self.tmp.cleanup()

    def upload(self, filename="new.png", user="alice"):
        file = UploadFile(file=io.BytesIO(ONE_PIXEL_PNG), filename=filename)
        with patch.object(storyboard_api.model_client, "load_vlm_config",
                          return_value={"model": "vlm"}), \
                patch.object(storyboard_api.vlm_client, "analyze_image",
                             return_value={"analysis": ANALYSIS}):
            return asyncio.run(
                storyboard_api.replace_shot_reference("p_ref", 1, file, user))

    def test_upload_replaces_reference_and_marks_shot_stale(self):
        result = self.upload()
        new_id = result["asset"]["asset_id"]
        self.assertTrue(new_id.startswith("ref_"))
        shot = next(item for item in self.project.storyboard["scenes"][0]["shot_list"])
        self.assertEqual(shot["reference_asset_ids"], [new_id])
        self.assertEqual(shot["must_keep"], ["木质栈道的走向"])
        self.assertEqual(self.project.storyboard["segments"][0]["status"], "stale")
        self.assertIn(new_id, self.project.visual_profile["reference_asset_ids"])
        self.assertTrue((self.asset_root / "references" / "p_ref"
                         / f"{new_id}.png").is_file())
        # 已持久化，刷新页面后仍是新图
        self.assertEqual(P.load_project("p_ref").storyboard["scenes"][0]["shot_list"][0]
                         ["reference_asset_ids"], [new_id])

    def test_rejects_non_image_file(self):
        file = UploadFile(file=io.BytesIO(b"not an image"), filename="x.png")
        with self.assertRaises(HTTPException) as result:
            asyncio.run(storyboard_api.replace_shot_reference("p_ref", 1, file, "alice"))
        self.assertEqual(result.exception.status_code, 400)
        self.assertEqual(result.exception.detail["code"], "invalid_image")


if __name__ == "__main__":
    unittest.main()
