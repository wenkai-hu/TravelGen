"""Agent 音色/配乐选择卡：试听数据、自定义音色解析与确认。

全程内存 + 假仓库，不读写测试临时文件（真实归档链路由 test_voice_upload 覆盖）。

Run: .venv/Scripts/python -m unittest discover -s backend -p test_agent_media.py -v
"""
import asyncio
import unittest
from unittest import mock

from app.agent import stages
from app.domain import project as P
from app.pipeline import media_catalog


class FakeStorage:
    """只实现 agent 选择卡用到的三个方法：列表、按 id 解析、落盘空操作。"""

    def __init__(self):
        self.voice_rows = []
        self.saved_projects = 0
        self.saved_tasks = []

    def voices(self, username):
        return [dict(item) for item in self.voice_rows]

    def voice_for_selection(self, username, vid):
        return next((dict(item) for item in self.voice_rows if item["voice_id"] == vid), None)

    def save_project(self, data, importing=False):
        self.saved_projects += 1
        return True

    def save_task(self, data, kind, importing=False):
        self.saved_tasks.append((kind, data["task_id"]))
        return True


class AgentMediaTests(unittest.TestCase):
    def setUp(self):
        self.previous_storage = P.STORAGE
        self.storage = FakeStorage()
        P.configure_storage(self.storage)
        self.project = P.Project(
            "p_agent_media",
            {"theme": "西湖", "duration_s": 20, "mode": "story", "resolution": "1080p"},
            username="alice",
        )
        P.PROJECTS[self.project.project_id] = self.project
        self.voice_tasks = []

    def tearDown(self):
        P.configure_storage(self.previous_storage)
        P.PROJECTS.pop("p_agent_media", None)
        for task_id in self.voice_tasks:
            P.VOICE_TASKS.pop(task_id, None)
        for task_id in getattr(self, "segment_tasks", []):
            P.SEGMENT_TASKS.pop(task_id, None)

    # ---- 构造候选 / 库内音色 ----

    def add_candidate(self, task_id="voice_candidate_1", status="completed",
                      description="低沉男声"):
        task = P.VoiceTask(task_id, self.project.project_id, {"description": description})
        task.status = status
        task.progress = 100 if status == "completed" else 20
        task.message = "自定义音色候选已生成，请试听确认"
        preview = f"/assets/media/voices/custom/{self.project.project_id}/{task_id}/reference_voice.wav"
        task.result = ({
            "status": "candidate_ready",
            "voice_id": f"custom_{task_id}",
            "name": "自定义音色",
            "description": description,
            "source": "custom",
            "reference_path": f"C:/fake/{task_id}/reference_voice.wav",
            "preview_url": preview,
            "reference_sha256": f"sha-{task_id}",
        } if status == "completed" else {})
        P.VOICE_TASKS[task_id] = task
        self.project.voice_tasks.append(task_id)
        self.voice_tasks.append(task_id)
        # 已完成的候选会被仓库归档进音色库；这里直接模拟归档结果
        if status == "completed":
            self.storage.voice_rows.append({
                "voice_id": f"custom_{task_id}",
                "name": "自定义音色",
                "description": description,
                "preview_url": preview,
                "reference_sha256": f"sha-{task_id}",
                "available": True,
            })
        return task

    def add_library_voice(self, voice_id="custom_upload_1", name="我的录音"):
        self.storage.voice_rows.append({
            "voice_id": voice_id,
            "name": name,
            "description": "我上传的参考音频",
            "preview_url": f"/assets/media/voices/custom/uploads/{voice_id}/reference_voice.wav",
            "available": True,
        })
        return next(item for item in self.storage.voice_rows if item["voice_id"] == voice_id)

    # ---- 选择卡数据 ----

    def test_media_payload_exposes_preview_and_candidate_data(self):
        self.add_candidate()
        payload = stages.media_payload(self.project)

        self.assertTrue(payload["voices"])
        self.assertTrue(all(item.get("preview_url") for item in payload["voices"]))
        self.assertTrue(all("local_path" not in item for item in payload["voices"]))
        self.assertTrue(all(item.get("preview_url") for item in payload["bgm"]))
        self.assertTrue(all("local_path" not in item for item in payload["bgm"]))

        # 生成完的候选同时进「候选列表」和「我的音色库」
        self.assertEqual([item["task_id"] for item in payload["voice_candidates"]],
                         ["voice_candidate_1"])
        candidate = payload["voice_candidates"][0]
        self.assertEqual(candidate["status"], "completed")
        self.assertTrue(candidate["result"]["preview_url"])
        self.assertNotIn("reference_path", candidate["result"])
        self.assertEqual([item["voice_id"] for item in payload["library_voices"]],
                         ["custom_voice_candidate_1"])
        self.assertTrue(payload["library_voices"][0]["preview_url"])

    def test_generating_candidate_is_visible_without_preview(self):
        self.add_candidate(task_id="voice_candidate_busy", status="generating")
        payload = stages.media_payload(self.project)
        candidate = payload["voice_candidates"][0]
        self.assertEqual(candidate["status"], "generating")
        self.assertEqual(candidate["result"], {})
        self.assertTrue(candidate["message"])

    def test_media_payload_reports_current_selected_voice_without_paths(self):
        self.add_candidate()
        stages._apply_voice(self.project, stages.resolve_voice(self.project, None, "voice_candidate_1"))
        payload = stages.media_payload(self.project)
        self.assertEqual(payload["current_voice_id"], "custom_voice_candidate_1")
        self.assertEqual(payload["current_voice"]["name"], "自定义音色")
        self.assertNotIn("reference_path", payload["current_voice"])

    # ---- 解析音色 ----

    def test_resolves_preset_with_reference_path(self):
        preset = media_catalog.voice_presets()[0]
        voice = stages.resolve_voice(self.project, preset["voice_id"])
        self.assertEqual(voice["source"], "preset")
        self.assertEqual(voice["voice_id"], preset["voice_id"])
        self.assertTrue(voice["reference_path"])

    def test_resolves_completed_candidate_by_task_and_by_voice_id(self):
        self.add_candidate()
        by_task = stages.resolve_voice(self.project, None, "voice_candidate_1")
        self.assertEqual(by_task["voice_id"], "custom_voice_candidate_1")
        self.assertTrue(by_task["reference_path"].endswith("reference_voice.wav"))

        by_id = stages.resolve_voice(self.project, "custom_voice_candidate_1")
        self.assertEqual(by_id["reference_sha256"], "sha-voice_candidate_1")

    def test_resolves_uploaded_library_voice(self):
        voice = self.add_library_voice()
        resolved = stages.resolve_voice(self.project, voice["voice_id"])
        self.assertEqual(resolved["voice_id"], voice["voice_id"])
        self.assertEqual(resolved["name"], "我的录音")

    def test_rejects_unfinished_or_unknown_voice(self):
        self.add_candidate(task_id="voice_candidate_busy", status="generating")
        with self.assertRaises(ValueError):
            stages.resolve_voice(self.project, None, "voice_candidate_busy")
        with self.assertRaises(ValueError):
            stages.resolve_voice(self.project, "custom_missing")
        with self.assertRaises(ValueError):
            stages.resolve_voice(self.project, None)

    def test_quick_mode_allows_no_voice(self):
        self.project.request["mode"] = "quick"
        self.assertIsNone(stages.resolve_voice(self.project, None))

    # ---- 写入项目 ----

    def test_apply_voice_bumps_version_once_per_sound(self):
        self.add_candidate()
        voice = stages.resolve_voice(self.project, None, "voice_candidate_1")
        stages._apply_voice(self.project, voice)
        self.assertEqual(self.project.voice["status"], "selected")
        self.assertEqual(self.project.voice["version"], 1)
        self.assertEqual(self.project.voice["voice_id"], "custom_voice_candidate_1")

        # 重复确认同一条音色：只刷新展示信息，版本不变
        stages._apply_voice(self.project, voice)
        self.assertEqual(self.project.voice["version"], 1)

        other = media_catalog.voice_presets()[1]
        stages._apply_voice(self.project, stages.resolve_voice(self.project, other["voice_id"]))
        self.assertEqual(self.project.voice["version"], 2)

    # ---- 逐镜头结果 ----

    def test_public_segment_results_keeps_failed_reason(self):
        self.project.voice = {"status": "selected", "version": 1,
                              "reference_sha256": "sha-current"}
        self.project.storyboard = {"segments": [
            {"segment_id": "seg_01", "shot_ids": [1], "status": "ready", "duration_ms": 5000},
            {"segment_id": "seg_02", "shot_ids": [2], "status": "stale", "duration_ms": 5000},
        ]}
        task = P.SegmentTask("st_test_segments", self.project.project_id, "batch", {})
        task.segments = [
            {"segment_id": "seg_01", "shot_ids": [1], "status": "completed",
             "voice_reference_sha256": "sha-current", "voice_version": 1},
            {"segment_id": "seg_02", "shot_ids": [2], "status": "failed",
             "error": "提交失败(400): InputImageSensitiveContentDetected"},
        ]
        P.SEGMENT_TASKS["st_test_segments"] = task
        self.project.segment_tasks = ["st_test_segments"]
        self.segment_tasks = ["st_test_segments"]

        items = stages.public_segment_results(self.project)
        self.assertEqual([item["segment_id"] for item in items], ["seg_01", "seg_02"])
        self.assertEqual(items[0]["status"], "completed")
        self.assertEqual(items[1]["status"], "failed")
        self.assertIn("InputImageSensitiveContentDetected", items[1]["error"])
        self.assertEqual(items[1]["shot_ids"], [2])

    # ---- 确认入口 ----

    def test_media_confirm_reports_unready_candidate_instead_of_silently_falling_back(self):
        self.add_candidate(task_id="voice_candidate_busy", status="generating")
        events = asyncio.run(self._collect(
            stages.run_media_confirm(self.project, None, None, None, False,
                                     "voice_candidate_busy")))

        self.assertEqual(events[0]["type"], "error")
        self.assertIn("还没生成完成", events[0]["message"])
        self.assertEqual(events[-1], {"type": "done", "status": "failed"})
        # 失败时不能把音色写进项目
        self.assertEqual(self.project.voice.get("voice_id", ""), "")

    # ---- 逐镜头生成（回归：进度事件曾引用未定义变量，一进循环就 NameError） ----

    def test_generate_segments_streams_progress_and_finishes(self):
        self.project.storyboard = {
            "storyboard_version": 3,
            "segments": [
                {"segment_id": "seg_01", "shot_ids": [1], "status": "pending", "duration_ms": 6000},
                {"segment_id": "seg_02", "shot_ids": [2], "status": "pending", "duration_ms": 6000},
            ],
        }
        self.project.voice = {"status": "selected", "version": 1, "reference_sha256": "sha-v1"}
        started_at = 1_700_000_000_000

        async def fake_run_segment_task(project, task, segment_ids):
            for item in task.segments:
                item["status"] = "completed"
                item["voice_reference_sha256"] = "sha-v1"
                item["voice_version"] = 1
            task.status = "completed"

        with mock.patch.object(stages.workflow, "_run_segment_task", fake_run_segment_task), \
                mock.patch.object(stages.model_client, "load_config", lambda: None):
            events = asyncio.run(self._collect(
                stages._generate_segments(self.project, started_at=started_at)))
        self.segment_tasks = list(self.project.segment_tasks)

        progress = [event for event in events if event["type"] == "progress"]
        self.assertTrue(progress, "逐镜头生成期间必须有心跳进度")
        # 计时起点沿用调用方那条 phase：自己另起一个会把前端已走的秒数重置回 0
        self.assertTrue(all(event["started_at"] == started_at for event in progress))
        cards = [event for event in events if event["type"] == "segments"]
        self.assertEqual(len(cards), 1)
        self.assertEqual((cards[0]["completed"], cards[0]["failed"]), (2, 0))
        self.assertEqual(events[-1], {"type": "done", "status": "video_ready"})

    def test_generate_segments_refuses_duplicate_submit_while_generating(self):
        self.project.storyboard = {
            "storyboard_version": 3,
            "segments": [{"segment_id": "seg_01", "shot_ids": [1],
                          "status": "generating", "duration_ms": 6000}],
        }
        self.project.voice = {"status": "selected", "version": 1, "reference_sha256": "sha-v1"}
        running = P.SegmentTask("st_running", self.project.project_id, "batch", {})
        running.init_segments([{"segment_id": "seg_01", "shot_ids": [1]}])
        running.segments[0]["status"] = "generating"
        P.SEGMENT_TASKS["st_running"] = running
        self.project.segment_tasks.append("st_running")
        self.segment_tasks = ["st_running"]

        events = asyncio.run(self._collect(stages._generate_segments(self.project)))

        self.assertEqual(events[0]["type"], "error")
        self.assertIn("重复扣费", events[0]["message"])
        self.assertEqual(events[-1]["type"], "done")
        # 没有另起一批任务：这批镜头还在跑
        self.assertEqual(self.project.segment_tasks, ["st_running"])

    # ---- 服务中断后重试（回归：failed 曾被状态机挡死，用户再也没有可点的按钮） ----

    def test_media_confirm_accepts_retry_after_service_interruption(self):
        from fastapi import HTTPException
        from fastapi.responses import StreamingResponse

        from app.api.routes import agent as agent_routes

        payload = agent_routes.AgentMediaConfirmRequest(
            voice_id="preset_any", bgm_id=None, explicit_none=True)
        self.project.voice = {"status": "selected", "version": 1, "voice_id": "preset_any"}

        # 重启时 repository.interrupt_unfinished 会把 generating 标成 failed：
        # 此时「确认并逐镜头生成视频」必须还能点，否则对话就卡死在中断状态。
        self.project.status, self.project.interrupted_stage = "failed", "generating"
        response = asyncio.run(agent_routes.agent_media_confirm(
            self.project.project_id, payload, user="alice"))
        self.assertIsInstance(response, StreamingResponse)

        # 但还没走到这一步的状态仍然要挡住（不能从草稿直接生成视频）
        self.project.status = "draft"
        with self.assertRaises(HTTPException) as caught:
            asyncio.run(agent_routes.agent_media_confirm(
                self.project.project_id, payload, user="alice"))
        self.assertEqual(caught.exception.status_code, 409)
        # 409 的文案会直接显示在对话框里：不能说英文状态名、更不能抛 Python 集合
        message = caught.exception.detail["message"]
        self.assertIn("草稿", message)
        self.assertNotIn("['", message)

    @staticmethod
    async def _collect(generator):
        return [event async for event in generator]


if __name__ == "__main__":
    unittest.main()
