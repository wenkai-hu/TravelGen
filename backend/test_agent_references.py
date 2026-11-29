# -*- coding: utf-8 -*-
"""Agent 选图卡候选分组的回归测试。

事故：选图卡每镜头只显示前 4 张（``picked[:4]``），而千帆搜到的图排在候选列表
前面、素材库 RAG 召回的图追加在末尾 —— 于是 RAG 召回成功也永远被截掉，
用户看不到、也就选不到，和工作台（不截断）不一致。

Run: .venv/Scripts/python -m unittest discover -s backend -p test_agent_references.py -v
"""
import unittest

from app.agent import references
from app.domain import project as P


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


if __name__ == "__main__":
    unittest.main()
