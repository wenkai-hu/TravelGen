"""Run: .venv/Scripts/python -m unittest tests.test_plan_reopen -v"""
import asyncio
import tempfile
import unittest
from pathlib import Path

from fastapi import HTTPException
from sqlalchemy import create_engine, event
from sqlalchemy.orm import Session

from app.db import Base, Library, User
from app.domain import project as P
from app.api.routes import projects as projects_api
from app.api.routes import storyboard as storyboard_api
from app.schemas import ConfirmPlanRequest
from app.services import workflow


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
        self.project.voice = {"status": "selected", "version": 1,
                              "reference_sha256": "voice-hash"}
        P.PROJECTS[self.project.project_id] = self.project
        self.project.dump()

    def tearDown(self):
        P.configure_storage(self.previous_storage)
        P.PROJECTS.pop("p_back", None)
        self.engine.dispose()
        self.tmp.cleanup()

    def reopen(self, allow_failed=False):
        req = storyboard_api.ReopenPlanRequest(allow_failed=True) if allow_failed else None
        return asyncio.run(storyboard_api.reopen_plan("p_back", req, "alice"))

    def read_project(self):
        return asyncio.run(projects_api.get_project("p_back", "alice"))

    def finish_all_segments(self, render_done=False):
        """把唯一的 Segment 标记成已生成（镜头全部完成），可再补一份成片。"""
        task = P.SegmentTask("st_back", "p_back", "single",
                             {"voice_reference_sha256": "voice-hash"})
        task.status = "completed"
        task.segments = [{"segment_id": "seg_001", "shot_ids": [1], "status": "completed",
                          "voice_reference_sha256": "voice-hash", "voice_version": 1}]
        task.dump()
        self.project.segment_tasks = [task.task_id]
        if render_done:
            self.project.render = {"status": "completed", "version": 1}
            self.project.final_video = {"status": "completed", "url": "/assets/renders/a.mp4",
                                        "preview_url": "/assets/renders/a.mp4"}
        self.project.dump()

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

    def test_reopen_survives_project_read(self):
        """回归：读一次项目不能把「已回退」重新推回分镜页。

        此前 GET /projects/{pid} 会用残留的镜头任务重算状态（全完成 → video_ready），
        前端刚跳回方案页就被下一次轮询弹回分镜页，表现为按钮只转一下。
        """
        self.finish_all_segments(render_done=True)
        self.reopen()

        fresh = self.read_project()

        self.assertEqual(fresh["status"], "waiting_confirm")
        self.assertEqual(fresh["progress"], 15)
        # 下游旧结果仍在库里，等重新确认时才作废
        self.assertEqual(fresh["storyboard"]["segments"][0]["segment_id"], "seg_001")
        self.assertEqual(self.project.status, "waiting_confirm")

    def test_resume_url_points_to_plan_after_reopen(self):
        self.finish_all_segments()
        self.reopen()
        self.assertEqual(workflow.project_resume_url(self.project), "/plan/p_back")

    def test_recompute_still_reconciles_finished_segments(self):
        """回退保护不能妨碍正常收敛：直播阶段全完成仍应变成「镜头已生成」。"""
        self.finish_all_segments()
        fresh = self.read_project()
        self.assertEqual(fresh["status"], "video_ready")

    def test_reconfirm_after_reopen_clears_downstream(self):
        self.reopen()
        asyncio.run(storyboard_api.confirm_plan(
            "p_back", ConfirmPlanRequest(copywriting="【0-30s】清晨的西湖，风很轻。"), "alice"))
        self.assertEqual(self.project.status, "plan_confirmed")
        self.assertEqual(self.project.storyboard, {})
        self.assertEqual(self.project.plan_version, 1)
        self.assertTrue(self.project.plan_id)

    def test_reopen_from_failed_keeps_copywriting(self):
        """工作台失败页回退：显式 allow_failed 才允许从 failed 回到方案页改文案。"""
        self.project.status = "failed"
        self.project.message = "分镜生成失败"
        self.project.dump()
        result = self.reopen(allow_failed=True)
        self.assertEqual(result["status"], "waiting_confirm")
        self.assertEqual(self.project.copywriting["paragraphs"][0]["text"], "清晨的西湖")

    def test_agent_reopen_without_allow_failed_keeps_failed_rejected(self):
        """agent 侧不传 allow_failed：failed 态仍按原守卫拒绝（不改 agent 现有行为）。"""
        self.project.status = "failed"
        self.project.dump()
        with self.assertRaises(HTTPException) as result:
            self.reopen()
        self.assertEqual(result.exception.status_code, 409)
        self.assertEqual(result.exception.detail["code"], "invalid_state")
        self.assertEqual(self.project.status, "failed")

    def test_failed_reopen_without_copywriting_is_rejected(self):
        self.project.status = "failed"
        self.project.copywriting = {}
        self.project.dump()
        with self.assertRaises(HTTPException) as result:
            self.reopen(allow_failed=True)
        self.assertEqual(result.exception.status_code, 409)
        self.assertEqual(self.project.status, "failed")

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
