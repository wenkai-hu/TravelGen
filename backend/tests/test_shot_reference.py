"""Run: .venv/Scripts/python -m unittest tests.test_shot_reference -v"""
import asyncio
import base64
import hashlib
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
from app.schemas import ShotPatch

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


class _ShotReferenceTestBase(unittest.TestCase):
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
            }, {
                "shot_id": 2, "segment_id": "seg_2",
                "prompt": "傍晚的湿地栈道", "narration": "夕阳落在水面",
                "duration_s": 10, "reference_asset_ids": [],
            }]}],
            "segments": [
                {"segment_id": "seg_1", "shot_ids": [1],
                 "duration_ms": 10000, "status": "completed"},
                {"segment_id": "seg_2", "shot_ids": [2],
                 "duration_ms": 10000, "status": "completed"},
            ],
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

    def add_library_image(self, username="alice", name="西湖素材"):
        """在图片素材库里放一张真实存在的图，返回公开视图。"""
        rel = Path("images") / f"{name}.png"
        path = self.asset_root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(ONE_PIXEL_PNG)
        return self.storage.add_image(
            username, source="manual", name=name, storage_key=rel.as_posix(),
            metadata={"sha256": hashlib.sha256(ONE_PIXEL_PNG).hexdigest(),
                      "analysis_status": "completed"})

    def replace_from_library(self, image_id, user="alice", shot_id=1):
        req = storyboard_api.LibraryShotReferenceRequest(image_id=image_id)
        with patch.object(storyboard_api.model_client, "load_vlm_config",
                          return_value={"model": "vlm"}), \
                patch.object(storyboard_api.vlm_client, "analyze_image",
                             return_value={"analysis": ANALYSIS}):
            return asyncio.run(
                storyboard_api.replace_shot_reference_from_library(
                    "p_ref", shot_id, req, user))


class ShotReferenceUploadTests(_ShotReferenceTestBase):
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


class ShotReferenceLibraryTests(_ShotReferenceTestBase):
    """「从素材库选图」和本机上传共用落盘/VLM/绑定逻辑，但入口与错误提示不同。"""

    def test_replace_from_library_binds_and_marks_shot_stale(self):
        record = self.add_library_image()
        result = self.replace_from_library(record["id"])
        new_id = result["asset"]["asset_id"]
        shot = next(item for item in self.project.storyboard["scenes"][0]["shot_list"])
        self.assertEqual(shot["reference_asset_ids"], [new_id])
        self.assertEqual(shot["must_keep"], ["木质栈道的走向"])
        self.assertEqual(self.project.storyboard["segments"][0]["status"], "stale")
        self.assertEqual(result["invalidated_segment_ids"], ["seg_1"])
        # 素材库原图仍在（复制一份进项目参考图，不动原图）
        self.assertTrue((self.asset_root / "images" / "西湖素材.png").is_file())
        self.assertTrue((self.asset_root / "references" / "p_ref"
                         / f"{new_id}.png").is_file())

    def test_unknown_library_image_returns_404(self):
        with self.assertRaises(HTTPException) as caught:
            self.replace_from_library("img_not_exist")
        self.assertEqual(caught.exception.status_code, 404)
        self.assertEqual(caught.exception.detail["code"], "image_not_found")

    def test_other_users_library_image_is_not_visible(self):
        with Session(self.engine) as db, db.begin():
            db.add(User(username="bob", password_hash="test"))
        record = self.add_library_image(username="bob", name="别人的图")
        with self.assertRaises(HTTPException) as caught:
            self.replace_from_library(record["id"])
        self.assertEqual(caught.exception.status_code, 404)

    def test_system_shared_image_can_be_used(self):
        rel = Path("images") / "system.png"
        path = self.asset_root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(ONE_PIXEL_PNG)
        record = self.storage.add_system_image(
            name="系统西湖", storage_key=rel.as_posix(),
            metadata={"sha256": hashlib.sha256(ONE_PIXEL_PNG).hexdigest()})
        result = self.replace_from_library(record["id"])
        self.assertTrue(result["asset"]["asset_id"].startswith("ref_"))

    def test_same_library_image_can_be_used_by_two_shots(self):
        """同一张素材图可以给不同 Shot 复用（不同镜头展现同一张照片的不同特点）。"""
        record = self.add_library_image()
        first = self.replace_from_library(record["id"], shot_id=1)
        second = self.replace_from_library(record["id"], shot_id=2)
        asset_id = first["asset"]["asset_id"]
        self.assertEqual(second["asset"]["asset_id"], asset_id)
        shots = self.project.storyboard["scenes"][0]["shot_list"]
        self.assertEqual(shots[0]["reference_asset_ids"], [asset_id])
        self.assertEqual(shots[1]["reference_asset_ids"], [asset_id])

    def test_update_shot_can_reuse_asset_used_by_another_shot(self):
        """PUT shot 时把已被镜头 1 使用的参考图给镜头 2，也不再报「只能使用一次」。"""
        result = asyncio.run(storyboard_api.update_shot(
            "p_ref", 2, ShotPatch(reference_asset_ids=["ref_old"]), "alice"))
        shots = self.project.storyboard["scenes"][0]["shot_list"]
        self.assertEqual(shots[0]["reference_asset_ids"], ["ref_old"])
        self.assertEqual(shots[1]["reference_asset_ids"], ["ref_old"])
        self.assertEqual(result["invalidated_segment_ids"], ["seg_2"])


if __name__ == "__main__":
    unittest.main()
