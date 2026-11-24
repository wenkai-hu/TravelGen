"""Run: .venv/Scripts/python -m unittest discover -s backend -p test_voice_upload.py -v"""
import asyncio
import math
import shutil
import struct
import tempfile
import unittest
import wave
from pathlib import Path

from fastapi import HTTPException
from sqlalchemy import create_engine, event
from sqlalchemy.orm import Session
from starlette.datastructures import UploadFile

from app.core import config
from app.db import Base, Library, User
from app.domain import project as P
from app.api.routes import voice as voice_api
from app.pipeline import voice_sample_pipeline as voices
from app.schemas import VoiceSelectionRequest

try:
    import imageio_ffmpeg  # noqa: F401
    import subprocess
    HAVE_FFMPEG = subprocess.run([imageio_ffmpeg.get_ffmpeg_exe(), "-version"],
                                 capture_output=True).returncode == 0
except Exception:  # 上传转码依赖 FFmpeg，缺失/不可执行时跳过需要转码的用例
    HAVE_FFMPEG = False


def write_tone(path: Path, seconds=2.0, rate=44100, freq=220.0, amplitude=0.35):
    """写一段单声道 PCM16 WAV：用于验证上传后的转码/截断结果。"""
    samples = (int(amplitude * 32767 * math.sin(2 * math.pi * freq * i / rate))
               for i in range(int(rate * seconds)))
    with wave.open(str(path), "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(rate)
        out.writeframes(b"".join(struct.pack("<h", value) for value in samples))


def write_silence(path: Path, seconds=2.0, rate=32000):
    with wave.open(str(path), "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(rate)
        out.writeframes(b"\x00\x00" * int(rate * seconds))


class VoiceUploadTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.root = Path(self.tmp.name)
        # 素材归档要求文件在 ASSET_ROOT 下；临时目录放在 assets/ 里，测试后整体删除。
        self.asset_root = Path(tempfile.mkdtemp(dir=config.ASSET_ROOT,
                                                prefix="test_voice_uploads_"))
        self.engine = create_engine("sqlite://")

        @event.listens_for(self.engine, "connect")
        def enable_fk(connection, _):
            connection.execute("PRAGMA foreign_keys=ON")

        Base.metadata.create_all(self.engine)
        with Session(self.engine) as db, db.begin():
            db.add_all([User(username="alice", password_hash="test"),
                        User(username="bob", password_hash="test")])
        self.storage = Library(self.engine, self.asset_root)
        self.previous_storage = P.STORAGE
        P.configure_storage(self.storage)
        self.previous_upload_root = voices.UPLOAD_ROOT
        voices.UPLOAD_ROOT = (self.asset_root / "media" / "voices" / "custom" / "uploads")
        self.project = P.Project("p_upload", {"theme": "西湖", "duration_s": 20},
                                 username="alice")
        P.PROJECTS[self.project.project_id] = self.project
        self.project.dump()

    def tearDown(self):
        P.configure_storage(self.previous_storage)
        voices.UPLOAD_ROOT = self.previous_upload_root
        P.PROJECTS.pop("p_upload", None)
        for task_id in list(P.VOICE_TASKS):
            P.VOICE_TASKS.pop(task_id, None)
        self.engine.dispose()
        shutil.rmtree(self.asset_root, ignore_errors=True)
        self.tmp.cleanup()

    def upload(self, path: Path, filename=None, name="我的旁白", description="低沉男声",
               user="alice", pid="p_upload"):
        with open(path, "rb") as handle:
            file = UploadFile(file=handle, filename=filename or path.name)
            return asyncio.run(voice_api.upload_voice(pid, file, name, description, user))

    @unittest.skipUnless(HAVE_FFMPEG, "需要 imageio-ffmpeg 转码上传音频")
    def test_upload_transcodes_archives_and_becomes_selectable(self):
        source = self.root / "my_voice.wav"
        write_tone(source, seconds=2.0)
        response = self.upload(source)
        voice = response["voice"]
        self.assertEqual(voice["name"], "我的旁白")
        self.assertEqual(voice["description"], "低沉男声")
        self.assertTrue(voice["available"])
        self.assertTrue(voice["preview_url"].startswith("/assets/"))

        library = self.storage.voices("alice")
        self.assertEqual([item["voice_id"] for item in library], [voice["voice_id"]])

        # 上传任务不该混进「自定义候选」列表。
        self.assertEqual(self.project.voice_tasks, [])

        saved = self.storage.voice_for_selection("alice", voice["voice_id"])
        self.assertEqual(saved["source"], "custom")
        self.assertEqual(saved["name"], "我的旁白")
        with wave.open(saved["reference_path"], "rb") as out:
            self.assertEqual((out.getframerate(), out.getnchannels(), out.getsampwidth()),
                             (32000, 2, 2))
            self.assertAlmostEqual(out.getnframes() / out.getframerate(), 2.0, delta=0.1)

        asyncio.run(voice_api.select_voice(
            "p_upload", VoiceSelectionRequest(voice_id=voice["voice_id"]), "alice"))
        self.assertEqual(self.project.voice["status"], "selected")
        self.assertEqual(self.project.voice["voice_id"], voice["voice_id"])

    @unittest.skipUnless(HAVE_FFMPEG, "需要 imageio-ffmpeg 转码上传音频")
    def test_long_upload_is_trimmed_to_reference_length(self):
        source = self.root / "long_voice.mp3"
        write_tone(source, seconds=voices.UPLOAD_MAX_SECONDS + 5)
        response = self.upload(source, filename="long_voice.mp3")
        saved = self.storage.voice_for_selection("alice", response["voice"]["voice_id"])
        with wave.open(saved["reference_path"], "rb") as out:
            self.assertLessEqual(out.getnframes() / out.getframerate(),
                                 voices.UPLOAD_MAX_SECONDS + 0.05)

    def test_rejects_unsupported_extension(self):
        source = self.root / "voice.txt"
        source.write_text("not audio", encoding="utf-8")
        with self.assertRaises(HTTPException) as result:
            self.upload(source)
        self.assertEqual(result.exception.status_code, 400)
        self.assertEqual(result.exception.detail["code"], "invalid_audio")
        self.assertEqual(self.storage.voices("alice"), [])

    @unittest.skipUnless(HAVE_FFMPEG, "需要 imageio-ffmpeg 转码上传音频")
    def test_rejects_silent_audio(self):
        source = self.root / "silence.wav"
        write_silence(source)
        with self.assertRaises(HTTPException) as result:
            self.upload(source)
        self.assertEqual(result.exception.status_code, 400)
        self.assertIn("人声", result.exception.detail["message"])
        self.assertEqual(self.storage.voices("alice"), [])

    @unittest.skipUnless(HAVE_FFMPEG, "需要 imageio-ffmpeg 转码上传音频")
    def test_rejects_too_short_audio(self):
        source = self.root / "short.wav"
        write_tone(source, seconds=0.3)
        with self.assertRaises(HTTPException) as result:
            self.upload(source)
        self.assertEqual(result.exception.status_code, 400)
        self.assertIn("太短", result.exception.detail["message"])

    def test_other_user_cannot_upload_into_project(self):
        source = self.root / "voice.wav"
        write_tone(source, seconds=1.0)
        with self.assertRaises(HTTPException) as result:
            self.upload(source, user="bob")
        self.assertEqual(result.exception.status_code, 404)
        self.assertEqual(self.storage.voices("bob"), [])
        self.assertEqual(self.storage.voices("alice"), [])


if __name__ == "__main__":
    unittest.main()
