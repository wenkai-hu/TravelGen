#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""TravelGen 成片 → LTX-2 LoRA 训练集（mp4 + 同名 txt 字幕）。

数据来源（默认合并，同一项目 DB 版本优先于磁盘 JSON）：
  experiments/results/05_pipeline/projects/*.json
  MySQL 项目表（--db）

字幕：分镜 shot.prompt 按 segment.shot_ids 拼起来（比发给 Seedance 的编译版干净，
不含"图片1"这类参考图指代）。--rewrite 用现有 kimi provider 改写成英文视觉描述，
LTX-2 的文本编码器是 Gemma-3，英文字幕效果更稳。

用法：
  python model_train/build_dataset.py --db --rewrite --holdout 4
  python model_train/build_dataset.py --dry-run        # 只统计不落盘

输出：
  model_train/dataset/      训练集  <id>.mp4 + <id>.txt
  model_train/dataset_eval/ 留出集（同格式，评估用）
  model_train/dataset_report.json
"""
import argparse
import json
import os
import random
import re
import shutil
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
PIPELINE_DIR = REPO / "experiments" / "results" / "05_pipeline"
PROJECTS_DIR = PIPELINE_DIR / "projects"
VIDEO_TASKS_DIR = PIPELINE_DIR / "video_tasks"
VIDEOS_DIR = REPO / "assets" / "videos"

# 旧契约（/api/v1/generate）的成片：assets/videos/vt_<日期>_<时分秒>_<hex>_<shot>.mp4
LEGACY_VIDEO_RE = re.compile(r"^(vt_\d{8}_\d{6}_[0-9a-f]+)_(\d+)\.mp4$")
DEFAULT_OUT = REPO / "model_train" / "dataset"
DEFAULT_EVAL_OUT = REPO / "model_train" / "dataset_eval"

REWRITE_SYSTEM = (
    "You write captions for video-LoRA training. Output one English sentence of at most "
    "60 words describing only what is visible: subject, setting, camera movement, light, "
    "mood. No bullets, no quotes, no reference-image wording, no narration, no commentary."
)


def log(msg):
    print(msg, flush=True)


def load_projects(use_db):
    """project_id -> project dict。DB 覆盖同名 JSON 文件。"""
    projects = {}
    for path in sorted(PROJECTS_DIR.glob("*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            log(f"跳过无法解析的项目文件 {path.name}: {exc}")
            continue
        if data.get("project_id"):
            projects[data["project_id"]] = data
    if use_db:
        sys.path.insert(0, str(REPO / "backend"))
        try:
            from db.library import Library
            for data in Library().projects():
                projects[data["project_id"]] = data
        except Exception as exc:  # MySQL 未启动 / 没配 db.async_url 时退化为纯文件
            log(f"[warn] 读数据库失败，仅使用磁盘 JSON：{exc}")
    return list(projects.values())


def shot_prompts(project):
    out = {}
    for scene in (project.get("storyboard") or {}).get("scenes", []):
        for shot in scene.get("shot_list", []):
            text = (shot.get("prompt") or shot.get("subject") or shot.get("narration") or "").strip()
            if text:
                out[int(shot["shot_id"])] = text
    return out


def caption_for(segment, shots):
    ids = segment.get("shot_ids") or []
    text = " ".join(shots[i] for i in ids if i in shots).strip()
    return text or " ".join(shots.values()).strip()


def project_clips(project):
    """返回 [(source_path, caption)]；优先 segment_results，其次扫 segment 文件夹。"""
    pid = project["project_id"]
    shots = shot_prompts(project)
    metas = {s["segment_id"]: s for s in (project.get("storyboard") or {}).get("segments", [])}
    results = project.get("segment_results") or {}
    clips, seen = [], set()

    for sid, result in results.items():
        if not isinstance(result, dict) or result.get("status") != "completed":
            continue
        source = result.get("normalized_av_path") or result.get("raw_path")
        caption = caption_for(metas.get(sid, {}), shots)
        if not source or not Path(source).is_file() or not caption:
            continue
        clips.append((Path(source), caption, sid))
        seen.add(sid)

    for sid, meta in metas.items():
        if sid in seen:
            continue
        folder = VIDEOS_DIR / pid / sid
        if not folder.is_dir():
            continue
        candidates = sorted(folder.glob("*_normalized_av.mp4")) or sorted(folder.glob("*_raw.mp4"))
        caption = caption_for(meta, shots)
        if candidates and caption:
            clips.append((candidates[0], caption, sid))

    return clips


def legacy_clips(project_by_id):
    """旧契约单镜头成片 → (source, caption, 'shot<N>')。"""
    tasks = {}
    for path in sorted(VIDEO_TASKS_DIR.glob("*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        tasks[data.get("task_id")] = data
    clips = []
    for video in sorted(VIDEOS_DIR.glob("*.mp4")):
        match = LEGACY_VIDEO_RE.match(video.name)
        if not match:
            continue
        task = tasks.get(match.group(1))
        project = project_by_id.get((task or {}).get("project_id"))
        shot_id = int(match.group(2))
        caption = shot_prompts(project).get(shot_id) if project else None
        if caption:
            clips.append((video, caption, f"shot{shot_id}", task.get("project_id", "legacy")))
    return clips


def rewrite_english(provider, caption):
    sys.path.insert(0, str(REPO / "backend"))
    from pipeline import model_client  # 导入即切直连，绕开 Windows 系统代理
    text = model_client.call_model(
        provider,
        [{"role": "system", "content": REWRITE_SYSTEM},
         {"role": "user", "content": caption}],
        temperature=0.3,
    )
    return text or caption


def ffmpeg_exe():
    exe = shutil.which("ffmpeg")
    if exe:
        return exe
    try:
        from imageio_ffmpeg import get_ffmpeg_exe
        return get_ffmpeg_exe()
    except ImportError:
        return None


def trim_video(ffmpeg, source, dest, seconds):
    """裁到前 N 秒并重编码；失败返回 False，调用方回退到原片复制。"""
    if not ffmpeg:
        return False
    # 长边压到 512（训练本来就会缩到这个预算），等比、宽高对齐 32；文件小一个数量级，传输快。
    scale = "scale=512:512:force_original_aspect_ratio=decrease:force_divisible_by=32"
    cmd = [ffmpeg, "-y", "-loglevel", "error", "-i", str(source), "-t", str(seconds),
           "-an", "-vf", scale, "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
           "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(dest)]
    try:
        result = subprocess.run(cmd, capture_output=True, timeout=180)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return result.returncode == 0 and dest.is_file() and dest.stat().st_size > 0


def safe_id(pid, sid):
    return f"{pid}_{sid}".replace("/", "_").replace("\\", "_")


def write_pair(source, caption, folder, clip_id, ffmpeg, max_seconds):
    folder.mkdir(parents=True, exist_ok=True)
    mp4 = folder / f"{clip_id}.mp4"
    if not mp4.exists():
        if max_seconds and trim_video(ffmpeg, source, mp4, max_seconds):
            pass
        else:
            shutil.copy2(source, mp4)
    (folder / f"{clip_id}.txt").write_text(caption.strip() + "\n", encoding="utf-8")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    parser.add_argument("--eval-out", type=Path, default=DEFAULT_EVAL_OUT)
    parser.add_argument("--db", action="store_true", help="同时读 MySQL 项目表")
    parser.add_argument("--rewrite", action="store_true", help="用 kimi 把字幕改写成英文")
    parser.add_argument("--max-seconds", type=float, default=6.0,
                        help="每片裁到前 N 秒（0 表示不裁）。默认 6s ≥ 训练 f121 所需帧数")
    parser.add_argument("--holdout", type=int, default=4, help="留出几个片段做评估")
    parser.add_argument("--limit", type=int, default=0, help="只用前 N 段（小规模试训，0=全部）")
    parser.add_argument("--seed", type=int, default=2026)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)

    projects = load_projects(args.db)
    project_by_id = {project["project_id"]: project for project in projects}
    clips = []
    for project in projects:
        for source, caption, sid in project_clips(project):
            clips.append({"project_id": project["project_id"], "segment_id": sid,
                          "source": str(source), "caption": caption})
    for source, caption, sid, pid in legacy_clips(project_by_id):
        clips.append({"project_id": pid, "segment_id": sid,
                      "source": str(source), "caption": caption})

    # 同一物理文件可能被 DB / JSON 两条路各算一次
    unique = {}
    for clip in clips:
        unique.setdefault(os.path.normcase(os.path.abspath(clip["source"])), clip)
    clips = list(unique.values())

    if args.rewrite:
        sys.path.insert(0, str(REPO / "backend"))
        from pipeline import model_client
        provider = model_client.load_config() if os.path.exists(REPO / "experiments" / "config.json") else None
        if provider is None:
            log("[warn] 没有可用的 kimi provider，字幕保持原文")
        else:
            for index, clip in enumerate(clips, 1):
                clip["caption"] = rewrite_english(provider, clip["caption"])
                log(f"  改写 {index}/{len(clips)}")
                clip["rewritten"] = True

    random.Random(args.seed).shuffle(clips)
    if args.limit:
        clips = clips[:args.limit]
    holdout = clips[:max(0, min(args.holdout, len(clips) - 1))]
    train = clips[len(holdout):]

    log(f"项目 {len(projects)} 个，可用片段 {len(clips)} 个；训练 {len(train)}，留出 {len(holdout)}")
    if args.dry_run:
        for clip in clips:
            log(f"  [{'eval' if clip in holdout else 'train'}] {clip['project_id']}/{clip['segment_id']} "
                f"{clip['caption'][:60]}")
        return 0
    if not train:
        log("没有可训练的片段，检查 assets/videos 与项目 JSON 是否齐全")
        return 1

    ffmpeg = ffmpeg_exe()
    for clip in train:
        write_pair(Path(clip["source"]), clip["caption"], args.out,
                   safe_id(clip["project_id"], clip["segment_id"]), ffmpeg, args.max_seconds)
    for clip in holdout:
        write_pair(Path(clip["source"]), clip["caption"], args.eval_out,
                   safe_id(clip["project_id"], clip["segment_id"]), ffmpeg, args.max_seconds)

    report = {
        "built_by": "model_train/build_dataset.py",
        "projects": len(projects),
        "clips_total": len(clips),
        "train": len(train),
        "eval": len(holdout),
        "rewritten_english": sum(1 for c in clips if c.get("rewritten")),
        "max_seconds": args.max_seconds,
        "train_files": [{"id": safe_id(c["project_id"], c["segment_id"]),
                         "project_id": c["project_id"], "segment_id": c["segment_id"],
                         "caption": c["caption"], "source": c["source"]} for c in train],
        "eval_files": [{"id": safe_id(c["project_id"], c["segment_id"]),
                        "caption": c["caption"], "source": c["source"]} for c in holdout],
    }
    (REPO / "model_train" / "dataset_report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    log(f"完成：{args.out} / {args.eval_out}；报告 model_train/dataset_report.json")
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    raise SystemExit(main())
