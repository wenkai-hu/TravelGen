# -*- coding: utf-8 -*-
"""用 Seedance 生成自定义参考音色候选，并抽取干净人声 WAV。"""
from __future__ import annotations

import hashlib
import shutil
from pathlib import Path

from . import ark_client, media_catalog, media_qc


from ..core.config import REPO

ROOT = REPO / "assets" / "media" / "voices" / "custom"
UPLOAD_ROOT = ROOT / "uploads"
TEST_NARRATION = "西湖的清晨，风把柳枝吹成了一句诗。"

# 用户自传音色：允许的容器、单文件上限，以及截取成参考音频的最长时长。
UPLOAD_SUFFIXES = {".mp3", ".wav", ".m4a", ".aac", ".ogg", ".oga", ".opus",
                   ".flac", ".webm", ".mp4"}
UPLOAD_MAX_BYTES = 25 * 1024 * 1024
UPLOAD_MAX_SECONDS = 15
UPLOAD_MIN_SECONDS = 0.8


POLICY_ERROR_MARKERS = ("PolicyViolation", "SensitiveContent", "copyright",
                        "Copyright", "版权", "敏感")


def is_policy_error(text: str) -> bool:
    """Seedance 的内容/版权策略拒绝：错误码里可能只有英文或只有中文。"""
    return any(marker in (text or "") for marker in POLICY_ERROR_MARKERS)


def build_prompt(description: str) -> str:
    return "\n".join([
        "生成一条用于确认中文解说音色的5秒短视频，声音质量是唯一重点。",
        f"旁白音色：{description.strip()}",
        "只由一名说话者用普通话自然朗读；保持同一个说话人，不唱歌，不添加其他对白。",
        "必须准确完整地朗读下面这句话，不增字、不删字、不换词：",
        f"“{TEST_NARRATION}”",
        "只生成干净旁白人声。绝对不要背景音乐、配乐、旋律、节奏铺底、环境声、拟音、"
        "乐器声、唱歌或哼唱。",
        # 不出现人物：既减少“画面里的小孩/名人”触发内容策略，也让样本只关注声音。
        "画面只显示中性纯色背景和简单原创几何图形，固定静帧；旁白为画外音，"
        "不出现人物、具体景点、作品素材、转场、字幕、文字、标志或水印。",
        "只使用原创声音：不使用名人、影视/动漫角色、未成年人或受版权保护的声线；"
        "如果描述指向这些，请改为成年人的原创旁白音色。",
    ])


def paths(project_id: str, task_id: str) -> tuple[Path, Path]:
    folder = ROOT / project_id / task_id
    folder.mkdir(parents=True, exist_ok=True)
    return folder / "seedance_raw.mp4", folder / "reference_voice.wav"


def upload_paths(project_id: str, task_id: str) -> tuple[Path, Path]:
    """用户上传的音色：原文件只做临时转换，保留统一格式的 WAV。"""
    folder = UPLOAD_ROOT / project_id / task_id
    folder.mkdir(parents=True, exist_ok=True)
    return folder / "upload_source", folder / "reference_voice.wav"


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _asset_url(path: Path) -> str:
    return "/assets/" + path.resolve().relative_to((REPO / "assets").resolve()).as_posix()


def finalize(project_id: str, task_id: str, raw_path: str | Path) -> dict:
    raw, wav = paths(project_id, task_id)
    raw_path = Path(raw_path)
    if raw_path.resolve() != raw.resolve():
        shutil.copy2(raw_path, raw)
    if not ark_client.extract_audio(str(raw), str(wav)):
        raise RuntimeError("Seedance 自定义音色视频没有可用音轨")
    analysis = media_qc.inspect_wav(wav, 5)
    return {
        "status": "candidate_ready",
        "voice_id": f"custom_{task_id}",
        "name": "自定义音色",
        "description": "由用户描述生成，确认后作为所有 Segment 的统一声音身份参考",
        "source": "custom",
        "reference_path": str(wav),
        "preview_url": _asset_url(wav),
        "reference_sha256": _sha256(wav),
        "raw_video_path": str(raw),
        "analysis": analysis,
    }


def mock_candidate(project_id: str, task_id: str, description: str) -> dict:
    """demo 模式复用首条正式预设，仍返回可试听的真实 WAV。"""
    presets = media_catalog.voice_presets()
    if not presets:
        raise RuntimeError("正式预设音色目录为空")
    _, wav = paths(project_id, task_id)
    shutil.copy2(presets[0]["local_path"], wav)
    return {
        "status": "candidate_ready",
        "voice_id": f"custom_{task_id}",
        "name": "自定义音色（演示）",
        "description": description,
        "source": "custom",
        "reference_path": str(wav),
        "preview_url": _asset_url(wav),
        "reference_sha256": _sha256(wav),
        "analysis": media_qc.inspect_wav(wav, 5.088),
    }


def store_upload(project_id: str, task_id: str, data: bytes, filename: str,
                 name: str | None = None, description: str | None = None) -> dict:
    """保存用户自己上传的参考音色，返回与自定义候选同形状的结果。

    放宽了音色来源：用户不必使用系统跑出来的声音，上传一段自己的录音即可。
    只接受 FFmpeg 能解出人声的音频，并统一成与预设一致的 32kHz 双声道 WAV，
    后续 Seedance 参考音频链路与生成音色完全一致。
    """
    suffix = Path(filename or "").suffix.lower()
    if suffix not in UPLOAD_SUFFIXES:
        raise ValueError("只支持 mp3 / wav / m4a / aac / ogg / flac / webm 等常见音频格式")
    source, wav = upload_paths(project_id, task_id)
    source = source.with_suffix(suffix)
    source.write_bytes(data)
    try:
        if not ark_client.normalize_audio(str(source), str(wav), UPLOAD_MAX_SECONDS):
            shutil.rmtree(wav.parent, ignore_errors=True)
            raise ValueError("读不到可用声音，请换一段能正常播放的音频")
    finally:
        source.unlink(missing_ok=True)

    analysis = media_qc.inspect_wav(wav)
    duration = float(analysis.get("duration_seconds") or 0)
    if not analysis.get("has_audio"):
        shutil.rmtree(wav.parent, ignore_errors=True)
        raise ValueError("没有检测到清晰人声，请上传说话的录音，不要静音或纯音乐")
    if duration < UPLOAD_MIN_SECONDS:
        shutil.rmtree(wav.parent, ignore_errors=True)
        raise ValueError("音频太短，请上传至少 1 秒的清晰人声")

    label = " ".join((name or Path(filename or "").stem or "我上传的音色").split())[:24]
    detail = " ".join((description or "").split())[:200]
    return {
        "status": "candidate_ready",
        "name": label or "我上传的音色",
        "description": detail or "用户上传的参考音频，可直接用于所有镜头",
        "source": "upload",
        "original_filename": Path(filename or "").name,
        "reference_path": str(wav),
        "preview_url": _asset_url(wav),
        "reference_sha256": _sha256(wav),
        "analysis": analysis,
    }
