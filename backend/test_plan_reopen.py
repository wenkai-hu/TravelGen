"""Run: .venv/Scripts/python -m unittest discover -s backend -p test_plan_reopen.py -v"""
import asyncio
import tempfile
import unittest
from pathlib import Path

from fastapi import HTTPException
from sqlalchemy import create_engine, event
from sqlalchemy.orm import Session

from app.db import Base, Library, User
from app.domain import project as P
from app.api.routes import storyboard as storyboard_api
from app.schemas import ConfirmPlanRequest


class PlanReopenTests(unittest.TestCase):
    """从分镜/音色阶段退回方案确认：只回退状态，重新确认时才作废下游。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.engine = create_engine("sqlite://")

        @event.listens_for(self.engine, "connect")
        def enable_fk(connection, _):
            connection.execute("PRAGMA foreign_keys=ON")

        Base.metadata.create_all(self.engine)
        with Session(self.engine) as db, db.begin():
            db.add(User(username="alice", password_hash="test"))
        self.storage = Library(self.engine, self.root)
        self.previous_storage = P.STORAGE
        P.configure_storage(self.storage)
        self.project = P.Project("p_back", {"theme": "西湖", "duration_s": 30},
                                 username="alice")
        self.project.status = "waiting_storyboard_confirm"
        self.project.storyboard = {"segments": [{"segment_id": "seg_001",
                                                 "shot_ids": [1], "duration_ms": 5000}]}
        self.project.copywriting = {"titles": ["西湖"], "hashtags": [],
                                    "paragraphs": [{"idx": 1, "text": "清晨的西湖",
                                                    "duration_s": 30}]}
        P.PROJECTS[self.project.project_id] = self.project
        self.project.dump()

    def tearDown(self):
        P.configure_storage(self.previous_storage)
        P.PROJECTS.pop("p_back", None)
        self.engine.dispose()
        self.tmp.cleanup()

    def reopen(self):
        return asyncio.run(storyboard_api.reopen_plan("p_back", "alice"))

    def test_reopen_only_rolls_back_status(self):
        storyboard = dict(self.project.storyboard)
        copywriting = dict(self.project.copywriting)
        plan_version = self.project.plan_version

        result = self.reopen()

        self.assertEqual(result["status"], "waiting_confirm")
        self.assertEqual(self.project.status, "waiting_confirm")
        self.assertEqual(self.project.progress, 15)
        # 回退本身不清空下游，等重新确认方案时才重做
        self.assertEqual(self.project.storyboard, storyboard)
        self.assertEqual(self.project.copywriting, copywriting)
        self.assertEqual(self.project.plan_version, plan_version)
        self.assertEqual(P.load_project("p_back").status, "waiting_confirm")

    def test_reconfirm_after_reopen_clears_downstream(self):
        self.reopen()
        asyncio.run(storyboard_api.confirm_plan(
            "p_back", ConfirmPlanRequest(copywriting="【0-30s】清晨的西湖，风很轻。"), "alice"))
        self.assertEqual(self.project.status, "plan_confirmed")
        self.assertEqual(self.project.storyboard, {})
        self.assertEqual(self.project.plan_version, 1)
        self.assertTrue(self.project.plan_id)

    def test_busy_render_is_rejected(self):
        self.project.render = {"status": "rendering"}
        with self.assertRaises(HTTPException) as result:
            self.reopen()
        self.assertEqual(result.exception.status_code, 409)
        self.assertEqual(result.exception.detail["code"], "project_busy")
        self.assertEqual(self.project.status, "waiting_storyboard_confirm")

    def test_wrong_state_is_rejected(self):
        self.project.status = "waiting_brief_confirm"
        with self.assertRaises(HTTPException) as result:
            self.reopen()
        self.assertEqual(result.exception.status_code, 409)
        self.assertEqual(result.exception.detail["code"], "invalid_state")


if __name__ == "__main__":
    unittest.main()
