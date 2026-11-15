#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""LTX-2 本地生成服务：模仿火山方舟视频任务协议，TravelGen 后端零改动接入。

  POST /contents/generations/tasks   {model, content:[{type:text|image_url|audio_url}],
                                      duration, resolution, ratio, generate_audio}
      → {"id": "ltx-..."}
  GET  /contents/generations/tasks/<id> → {"status": queued|running|succeeded|failed,
                                           "content": {"video_url": "http://<host>:<port>/files/x.mp4"}}
  GET  /files/<name>                 输出 mp4
  GET  /health

单 worker 串行（MLX 显存独占），任务排队。只用标准库，Mac 上无需 pip 安装。

  python3 serve.py --port 8008 --lora runs/zjlv-v1/lora-final.safetensors --trigger ZJLV

参考约束：LTX-2 的 generate 只吃一张首帧图（多图/参考音色忽略并记日志），
画幅必须是 64 的倍数，帧数必须是 8n+1。
"""
import argparse
import base64
import json
import os
import queue
import re
import subprocess
import sys
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import quote, unquote, urlparse
from urllib.request import urlopen

# (ratio, resolution) → (width, height)，宽高都是 64 的倍数
SIZES = {
    ("9:16", "720p"): (512, 896),
    ("9:16", "1080p"): (576, 1024),
    ("16:9", "720p"): (896, 512),
    ("16:9", "1080p"): (1024, 576),
    ("1:1", "720p"): (640, 640),
    ("1:1", "1080p"): (768, 768),
}
DEFAULT_SIZE = (512, 896)
FPS = 24
MAX_FRAMES = 481  # 20s @24fps，模型 RoPE 上限

TASKS = {}
QUEUE = queue.Queue()
LOCK = threading.Lock()
CFG = None


def geometry(ratio, resolution):
    return SIZES.get((ratio or "9:16", resolution or "720p"), DEFAULT_SIZE)


def frames_for(duration):
    """秒 → 最近的 8n+1 帧数，且不短于请求时长（后端 Composer 按时长裁剪）。"""
    need = max(9, round(float(duration or 5) * FPS))
    frames = ((need - 1 + 7) // 8) * 8 + 1
    return min(MAX_FRAMES, frames)


def data_uri_to_file(uri, dest):
    match = re.match(r"data:([^;,]+);base64,(.*)", uri or "", re.S)
    if match:
        dest.write_bytes(base64.b64decode(match.group(2)))
        return True
    if (uri or "").startswith(("http://", "https://")):
        with urlopen(uri, timeout=60) as response:
            dest.write_bytes(response.read())
        return True
    return False


def visual_prompt(text):
    """TravelGen 的编译版 prompt 含旁白/声音规则，LTX 只吃画面描述，抽 Shot 行即可。"""
    if "【" not in text:
        return text
    shots = re.findall(r"Shot \d+（[^）]*）：(.*?)。旁白安排", text, re.S)
    if not shots:
        return text
    head = text.split("【", 1)[0].strip()
    return (head + " " + " ".join(shots)).strip()


def build_command(task):
    args = [CFG.bin, "generate", task["prompt"],
            "-w", str(task["width"]), "-h", str(task["height"]),
            "-f", str(task["frames"]), "-o", str(task["out"]),
            "--transformer-quant", CFG.quant]
    if CFG.model:
        args += ["--model", CFG.model]
    if CFG.lora:
        args += ["--lora", CFG.lora, "--lora-scale", str(CFG.lora_scale)]
    if task.get("image"):
        args += ["--image", task["image"]]
    if task.get("audio"):
        args += ["--audio"]
    return args


def worker():
    while True:
        task_id = QUEUE.get()
        with LOCK:
            task = TASKS[task_id]
            task["status"] = "running"
        try:
            command = build_command(task)
            log_path = Path(CFG.out) / f"{task_id}.log"
            with open(log_path, "wb") as log_file:
                result = subprocess.run(command, stdout=log_file, stderr=subprocess.STDOUT,
                                        timeout=CFG.timeout)
            if result.returncode != 0 or not Path(task["out"]).is_file():
                raise RuntimeError(f"ltx-video 退出码 {result.returncode}，日志 {log_path}")
            with LOCK:
                task["status"] = "succeeded"
        except Exception as exc:
            with LOCK:
                task["status"] = "failed"
                task["error"] = str(exc)[:500]
        finally:
            QUEUE.task_done()


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        sys.stderr.write("%s %s\n" % (self.log_date_time_string(), fmt % args))

    def _json(self, status, payload):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _public_base(self):
        if CFG.public_url:
            return CFG.public_url.rstrip("/")
        host = self.headers.get("Host") or f"{CFG.host}:{CFG.port}"
        return f"http://{host}"

    def do_GET(self):
        path = urlparse(self.path).path
        if path == "/health":
            with LOCK:
                pending = sum(1 for t in TASKS.values() if t["status"] in ("queued", "running"))
            return self._json(200, {"status": "ok", "pending": pending, "lora": CFG.lora})
        if path.startswith("/contents/generations/tasks/"):
            task_id = path.rsplit("/", 1)[-1]
            with LOCK:
                task = TASKS.get(task_id)
                if task is None:
                    return self._json(404, {"error": "task_not_found"})
                status, error = task["status"], task.get("error")
                name = Path(task["out"]).name
            payload = {"id": task_id, "status": status}
            if error:
                payload["error"] = error
            if status == "succeeded":
                payload["content"] = {"video_url": f"{self._public_base()}/files/{quote(name)}"}
            return self._json(200, payload)
        if path.startswith("/files/"):
            return self._serve_file(unquote(path[len("/files/"):]))
        return self._json(404, {"error": "not_found"})

    def _serve_file(self, name):
        root = Path(CFG.out).resolve()
        target = (root / name).resolve()
        if not target.is_file() or root not in target.parents:
            return self._json(404, {"error": "file_not_found"})
        size = target.stat().st_size
        self.send_response(200)
        self.send_header("Content-Type", "video/mp4")
        self.send_header("Content-Length", str(size))
        self.end_headers()
        with open(target, "rb") as handle:
            while chunk := handle.read(1 << 20):
                self.wfile.write(chunk)

    def do_POST(self):
        if urlparse(self.path).path != "/contents/generations/tasks":
            return self._json(404, {"error": "not_found"})
        length = int(self.headers.get("Content-Length") or 0)
        try:
            body = json.loads(self.rfile.read(length) or b"{}")
        except ValueError:
            return self._json(400, {"error": "invalid_json"})
        try:
            return self._submit(body)
        except Exception as exc:
            return self._json(400, {"error": str(exc)[:300]})

    def _submit(self, body):
        content = body.get("content") or []
        text = " ".join(item.get("text", "") for item in content if item.get("type") == "text").strip()
        if not text:
            raise ValueError("content 里没有 text")
        images = [item["image_url"]["url"] for item in content
                  if item.get("type") == "image_url" and isinstance(item.get("image_url"), dict)]
        audio_refs = [item for item in content if item.get("type") in ("audio_url", "video_url")]

        task_id = "ltx-" + uuid.uuid4().hex[:12]
        width, height = geometry(body.get("ratio"), body.get("resolution"))
        frames = frames_for(body.get("duration"))
        out = Path(CFG.out) / f"{task_id}.mp4"
        text = visual_prompt(text)
        prompt = text if not CFG.trigger or text.startswith(CFG.trigger) else f"{CFG.trigger} {text}"

        image_path = None
        if images:
            suffix = ".png" if images[0].startswith("data:image/png") else ".jpg"
            candidate = Path(CFG.out) / f"{task_id}_ref{suffix}"
            if data_uri_to_file(images[0], candidate):
                image_path = str(candidate)
            if len(images) > 1:
                sys.stderr.write(f"[{task_id}] 忽略 {len(images) - 1} 张额外参考图\n")
        if audio_refs:
            sys.stderr.write(f"[{task_id}] 忽略参考音频/视频（LTX-2 不支持音色条件）\n")

        task = {"id": task_id, "status": "queued", "out": str(out), "prompt": prompt,
                "width": width, "height": height, "frames": frames,
                "image": image_path, "audio": bool(body.get("generate_audio")),
                "created_at": time.time()}
        with LOCK:
            TASKS[task_id] = task
        QUEUE.put(task_id)
        self.log_message("submit %s %dx%d f%d %s", task_id, width, height, frames, prompt[:40])
        return self._json(200, {"id": task_id})


def self_test():
    assert geometry("9:16", "720p") == (512, 896)
    assert all(w % 64 == 0 and h % 64 == 0 for w, h in SIZES.values())
    assert frames_for(5) == 121, frames_for(5)
    assert (frames_for(6) - 1) % 8 == 0 and frames_for(6) >= 144
    assert frames_for(20) == MAX_FRAMES
    sample = ("生成一条完整的5秒文旅短片。\n【声音身份参考】\n@音频1...\n【画面与声音时间线】\n"
              "Shot 1（0–5秒，使用图片1）：写实地面平视全景，清晨西湖。旁白安排：无。环境声...")
    assert visual_prompt(sample).endswith("清晨西湖"), visual_prompt(sample)
    assert visual_prompt("plain prompt") == "plain prompt"
    print("self-test ok")


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--bin", default=os.environ.get("LTX_BIN", "ltx-video"))
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=8008)
    parser.add_argument("--lora", default=os.environ.get("LTX_LORA", ""))
    parser.add_argument("--lora-scale", type=float, default=1.0)
    parser.add_argument("--trigger", default=os.environ.get("LTX_TRIGGER", ""))
    parser.add_argument("--quant", default=os.environ.get("LTX_QUANT", "bf16"))
    parser.add_argument("--model", default=os.environ.get("LTX_MODEL", "dev"),
                        help="训练用 dev，推理也必须 dev；空字符串走 CLI 默认")
    parser.add_argument("--out", default=str(Path(__file__).resolve().parent / "outputs"))
    parser.add_argument("--timeout", type=int, default=5400)
    parser.add_argument("--public-url", default="", help="返回给后端的下载地址前缀，默认按 Host 头")
    parser.add_argument("--self-test", action="store_true")
    args = parser.parse_args(argv)
    if args.self_test:
        return self_test()

    global CFG
    CFG = args
    Path(args.out).mkdir(parents=True, exist_ok=True)
    threading.Thread(target=worker, daemon=True).start()
    server = ThreadingHTTPServer((args.host, args.port), Handler)
    print(f"LTX 本地服务 http://{args.host}:{args.port}  model={args.model} quant={args.quant} "
          f"lora={args.lora or '无'} trigger={args.trigger or '无'}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    raise SystemExit(main())
