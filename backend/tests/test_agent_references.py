# -*- coding: utf-8 -*-
"""Agent 选图卡候选分组的回归测试。

事故：选图卡每镜头只显示前 4 张（``picked[:4]``），而千帆搜到的图排在候选列表
前面、素材库 RAG 召回的图追加在末尾 —— 于是 RAG 召回成功也永远被截掉，
用户看不到、也就选不到，和工作台（不截断）不一致。

另外覆盖「agent 选图卡也能上传自己的图」：和工作台共用
``POST /projects/{pid}/reference-uploads``，需要确认 agent 的选图状态
（``waiting_reference_confirm``）在这个接口的白名单里，且上传图会按镜头进卡。

Run: .venv/Scripts/python -m unittest tests.test_agent_references -v
"""
import asyncio
import io
import os
import sys
import unittest
from unittest import mock

from starlette.datastructures import UploadFile

BACKEND = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if BACKEND not in sys.path:
    sys.path.insert(0, BACKEND)

from app.agent import references  # noqa: E402
from app.api.routes import references as references_api  # noqa: E402
from app.domain import project as P  # noqa: E402
from app.pipeline import visual_rag  # noqa: E402


class GroupCandidatesTests(unittest.TestCase):
    def make_project(self, candidates, shots=None):
        project = P.Project("p_test_group", {"theme": "西湖"}, username="alice")
        project.planning = {"shot_wishlist": shots or [
            {"shot_index": 1, "subject": "苏堤六桥", "shot_size": "大远景", "time_of_day": "清晨"},
            {"shot_index": 2, "subject": "北山街梧桐", "shot_size": "中景", "time_of_day": "上午"},
        ]}
        project.reference_candidates = candidates
        return project

    @staticmethod
    def candidate(index, provider, url):
        return {"candidate_id": f"{provider}_{index}", "provider": provider,
                "image_url": url, "shot_index": 1, "title": f"{provider}"}

    def test_keeps_rag_candidates_after_qianfan(self):
        """7 条候选（5 千帆 + 2 RAG）必须全部保留，不能被截成 4 条。"""
        candidates = [self.candidate(i, "qianfan_image_search", f"https://x/{i}.jpg")
                      for i in range(5)]
        candidates += [
            {"candidate_id": "rag_img_a", "provider": "rag_library",
             "image_url": "/assets/library/images/a.jpg", "shot_index": 1, "title": "西湖"},
            {"candidate_id": "rag_img_b", "provider": "rag_library",
             "image_url": "/assets/library/images/b.jpg", "shot_index": 1, "title": "西湖断桥"},
        ]
        groups = references._group_candidates(self.make_project(candidates))

        shot1 = groups[0]
        self.assertEqual(len(shot1["candidates"]), 7, "RAG 候选被截掉了")
        ids = [c["candidate_id"] for c in shot1["candidates"]]
        self.assertIn("rag_img_a", ids)
        self.assertIn("rag_img_b", ids)
        # 顺序保持候选池原序：千帆在前、RAG 在后
        self.assertEqual(ids[-2:], ["rag_img_a", "rag_img_b"])
        # 来源要透出，前端才能给素材库图加角标
        providers = {c["candidate_id"]: c["provider"] for c in shot1["candidates"]}
        self.assertEqual(providers["rag_img_a"], "rag_library")
        self.assertEqual(providers["qianfan_image_search_0"], "qianfan_image_search")

    def test_rag_candidate_keeps_library_url(self):
        """RAG 候选没有 cached_url，必须原样透出 /assets/library/images/ 静态路径。"""
        candidates = [{"candidate_id": "rag_img_a", "provider": "rag_library",
                       "image_url": "/assets/library/images/a.jpg", "shot_index": 1,
                       "title": "西湖"}]
        groups = references._group_candidates(self.make_project(candidates))
        self.assertEqual(groups[0]["candidates"][0]["image_url"],
                         "/assets/library/images/a.jpg")

    def test_falls_back_to_generic_when_shot_has_no_candidates(self):
        """没有绑定镜头的候选（用户上传）作为兜底，且同样不截断。"""
        candidates = [{"candidate_id": f"user_{i}", "provider": "user",
                       "image_url": f"https://u/{i}.jpg", "shot_index": None, "title": "我的图"}
                      for i in range(6)]
        groups = references._group_candidates(self.make_project(candidates))
        self.assertEqual(len(groups[0]["candidates"]), 6)
        self.assertEqual(len(groups[1]["candidates"]), 6)

    def test_shot_with_own_candidates_ignores_generic(self):
        candidates = [
            {"candidate_id": "own", "provider": "qianfan_image_search",
             "image_url": "https://x/1.jpg", "shot_index": 1, "title": "苏堤"},
            {"candidate_id": "generic", "provider": "user",
             "image_url": "https://u/1.jpg", "shot_index": None, "title": "我的图"},
        ]
        groups = references._group_candidates(self.make_project(candidates))
        self.assertEqual([c["candidate_id"] for c in groups[0]["candidates"]], ["own"])
        self.assertEqual([c["candidate_id"] for c in groups[1]["candidates"]], ["generic"])

    def test_no_truncation_constant_left(self):
        """每镜头展示上限已移除：和工作台一致，展示该镜头全部候选。"""
        self.assertFalse(hasattr(references, "MAX_PER_SHOT"))


class _FakeStorage:
    """内存存储，避免测试写磁盘（Project.dump 的落盘目标）。"""

    def __init__(self):
        self.projects = {}

    def save_project(self, data):
        self.projects[data["project_id"]] = data

    def save_task(self, data, kind):
        pass

    def projects(self, username=None):
        return list(self.projects.values())

    def get_project(self, pid):
        return self.projects.get(pid)

    def get_task(self, tid, kind):
        return None


class AgentUploadTests(unittest.TestCase):
    """agent 选图卡的手动上传：复用工作台上传接口，按镜头登记成 user 候选。"""

    PID = "p_agent_upload"

    def setUp(self):
        self._old_storage = P.STORAGE
        P.STORAGE = _FakeStorage()

        self.project = P.Project(self.PID, {"city": "杭州", "location": "西湖"},
                                 username="alice")
        self.project.status = "waiting_reference_confirm"
        self.project.planning = {"shot_wishlist": [
            {"shot_index": 1, "subject": "西湖水面", "shot_size": "大远景",
             "time_of_day": "清晨"},
            {"shot_index": 2, "subject": "集贤亭莲池", "shot_size": "全景",
             "time_of_day": "黄昏"},
        ]}
        self.project.reference_candidates = [
            {"candidate_id": "ref_q1", "provider": "qianfan_image_search",
             "image_url": "https://x/1.jpg", "shot_index": 1, "title": "西湖"},
            {"candidate_id": "ref_rag2", "provider": "rag_library",
             "image_url": "/assets/library/images/a.jpg", "shot_index": 2,
             "title": "西湖荷塘"},
        ]
        P.PROJECTS[self.PID] = self.project
        self.project.dump()

    def tearDown(self):
        P.PROJECTS.pop(self.PID, None)
        P.STORAGE = self._old_storage

    def upload(self, shot_index=2):
        """走一遍上传接口；图片落盘用替身，避免单测依赖磁盘/沙箱可写目录。"""
        file = UploadFile(file=io.BytesIO(b"fake-image-bytes"), filename="mine.png")

        def fake_store(project_id, data, city, location, filename=""):
            return {"asset_id": "ref_user1",
                    "cached_url": f"/assets/references/{project_id}/ref_user1.png"}

        with mock.patch.object(visual_rag, "store_upload", fake_store):
            return asyncio.run(references_api.add_reference_source(
                self.PID, file=file, url=None, shot_index=shot_index, user="alice"))

    def test_upload_registers_user_candidate_for_its_shot(self):
        result = self.upload(shot_index=2)
        candidate = result["candidate"]
        self.assertIsNotNone(candidate, "上传后必须能在候选池里查到这张图")
        self.assertEqual(candidate["provider"], "user")
        self.assertEqual(candidate["shot_index"], 2)
        self.assertTrue(candidate["image_url"].startswith(
            f"/assets/references/{self.PID}/"), candidate["image_url"])
        # 用户图排在候选池最前面（和工作台一致），并出现在被指派镜头的选图卡里
        self.assertEqual(self.project.reference_candidates[0]["candidate_id"],
                         candidate["candidate_id"])
        groups = references._group_candidates(self.project)
        shot2 = next(g for g in groups if g["shot_index"] == 2)
        ids = [c["candidate_id"] for c in shot2["candidates"]]
        self.assertEqual(ids[0], candidate["candidate_id"])
        providers = {c["candidate_id"]: c["provider"] for c in shot2["candidates"]}
        self.assertEqual(providers["ref_rag2"], "rag_library")
        # 上传不能动项目状态：卡片还在等用户确认
        self.assertEqual(self.project.status, "waiting_reference_confirm")

    def test_upload_rejected_outside_reference_selection(self):
        """离开选图阶段后（例如已经在生成）不能再往候选池塞图。"""
        from fastapi import HTTPException

        self.project.status = "generating"
        with self.assertRaises(HTTPException) as caught:
            self.upload(shot_index=1)
        self.assertEqual(caught.exception.status_code, 409)
        self.assertEqual(caught.exception.detail["code"], "invalid_state")


if __name__ == "__main__":
    unittest.main()
