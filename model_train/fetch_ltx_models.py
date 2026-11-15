#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""下载 LTX-2.3 MLX 最小可跑权重（q4）到本地，支持断点续传与多连接并行。

用法（在仓库根目录）：
  python model_train/fetch_ltx_models.py                 # 下载全部到 model_train/models/
  python model_train/fetch_ltx_models.py --list          # 只看清单
  python model_train/fetch_ltx_models.py --only small    # 只下小文件（配置/tokenizer），几十 MB
  HF_ENDPOINT=https://hf-mirror.com python ...           # 默认已是镜像

断点续传：每个文件按 2MB 分块存到 <文件>.parts/，中断后重跑只补缺块。
"""
import argparse
import os
import sys
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
DEFAULT_DEST = REPO / "model_train" / "models"

# (repo, 文件名, 字节数, 是否"小文件")
LTX = "dgrauet/ltx-2.3-mlx-q4"
GEMMA = "mlx-community/gemma-3-12b-it-4bit"

MANIFEST = [
    (LTX, "config.json", 951, 1),
    (LTX, "embedded_config.json", 7234, 1),
    (LTX, "split_model.json", 1893, 1),
    (LTX, "quantize_config.json", 100, 1),
    (GEMMA, "tokenizer.model", 4689074, 1),
    (GEMMA, "tokenizer_config.json", 1157007, 1),
    (GEMMA, "config.json", 1141, 1),
    (GEMMA, "generation_config.json", 192, 1),
    (GEMMA, "preprocessor_config.json", 570, 1),
    (GEMMA, "processor_config.json", 70, 1),
    (GEMMA, "special_tokens_map.json", 662, 1),
    (GEMMA, "added_tokens.json", 35, 1),
    (GEMMA, "chat_template.json", 1615, 1),
    (GEMMA, "model.safetensors.index.json", 108605, 1),
    (GEMMA, "tokenizer.json", 33384568, 1),
    (LTX, "audio_vae.safetensors", 106509048, 0),
    (LTX, "vocoder.safetensors", 258313851, 0),
    (LTX, "vae_encoder.safetensors", 637885319, 0),
    (LTX, "vae_decoder.safetensors", 814349531, 0),
    (GEMMA, "model-00002-of-00002.safetensors", 2661219935, 0),
    (GEMMA, "model-00001-of-00002.safetensors", 5367455313, 0),
    (LTX, "connector.safetensors", 6344495512, 0),
    (LTX, "transformer-dev.safetensors", 11322002285, 0),
]


def log(msg):
    print(time.strftime("[%H:%M:%S] ") + msg, flush=True)


def url_for(endpoint, repo, name):
    return f"{endpoint.rstrip('/')}/{repo}/resolve/main/{name}"


def part_ok(part, want):
    return part.is_file() and part.stat().st_size == want


def fetch_chunk(url, parts, idx, start, end, attempts=6):
    want = end - start + 1
    part = parts / str(idx)
    if part_ok(part, want):
        return want
    for attempt in range(attempts):
        try:
            req = urllib.request.Request(url, headers={
                "Range": f"bytes={start}-{end}",
                "User-Agent": "Mozilla/5.0 travelgen-train",
            })
            with urllib.request.urlopen(req, timeout=60) as resp:
                data = resp.read()
            if len(data) != want:
                raise IOError(f"短读 {len(data)}/{want}")
            tmp = parts / f"{idx}.tmp"
            tmp.write_bytes(data)
            os.replace(tmp, part)
            return want
        except Exception as exc:  # 网络抖动很常见，重试而不是退出
            if attempt == attempts - 1:
                log(f"  块 {idx} 失败: {exc}")
            time.sleep(2 + attempt * 2)
    return 0


def fetch_file(endpoint, repo, name, size, dest, workers, chunk, small=False):
    url = url_for(endpoint, repo, name)
    out = dest / repo.split("/")[-1] / name
    out.parent.mkdir(parents=True, exist_ok=True)
    if out.is_file() and out.stat().st_size == size:
        log(f"跳过 {name}")
        return True

    if small:
        for attempt in range(6):
            try:
                req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
                with urllib.request.urlopen(req, timeout=120) as resp:
                    data = resp.read()
                if len(data) != size:
                    raise IOError(f"大小不符 {len(data)}/{size}")
                out.write_bytes(data)
                log(f"完成 {name}")
                return True
            except Exception as exc:
                if attempt == 5:
                    log(f"失败 {name}: {exc}")
                time.sleep(3)
        return False

    parts = out.parent / (name + ".parts")
    parts.mkdir(exist_ok=True)
    count = (size + chunk - 1) // chunk
    log(f"开始 {name} ({size / 1e9:.2f} GB, {count} 块, {workers} 连接)")
    t0 = time.time()
    done = [0]

    def one(i):
        start = i * chunk
        end = min(start + chunk - 1, size - 1)
        got = fetch_chunk(url, parts, i, start, end)
        done[0] += got
        return got

    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = [pool.submit(one, i) for i in range(count)]
        while True:
            if all(f.done() for f in futures):
                break
            time.sleep(15)
            got = done[0]
            elapsed = max(time.time() - t0, 1)
            log(f"  {name}: {got / 1e6:.0f}/{size / 1e6:.0f} MB "
                f"({got / 1e6 / elapsed * 1000:.0f} KB/s)")
        ok = sum(f.result() for f in futures)

    if ok != size:
        log(f"未完成 {name}: {ok}/{size} 字节，重跑会自动续传")
        return False

    log(f"拼接 {name}")
    tmp = out.with_suffix(out.suffix + ".tmp")
    with open(tmp, "wb") as fh:
        for i in range(count):
            with open(parts / str(i), "rb") as src:
                while True:
                    buf = src.read(8 << 20)
                    if not buf:
                        break
                    fh.write(buf)
    os.replace(tmp, out)
    if out.stat().st_size != size:
        log(f"大小校验失败 {name}")
        return False
    for p in parts.iterdir():
        p.unlink()
    parts.rmdir()
    log(f"完成 {name}，用时 {(time.time() - t0) / 60:.0f} 分钟")
    return True


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--dest", type=Path, default=DEFAULT_DEST)
    ap.add_argument("--endpoint", default=os.environ.get("HF_ENDPOINT", "https://hf-mirror.com"))
    ap.add_argument("--workers", type=int, default=8)
    ap.add_argument("--chunk-mb", type=int, default=2)
    ap.add_argument("--only", choices=["small", "big"], help="只下小文件或只下权重")
    ap.add_argument("--list", action="store_true")
    args = ap.parse_args(argv)

    items = [m for m in MANIFEST if args.only is None or (m[3] == 1) == (args.only == "small")]
    total = sum(m[2] for m in items)
    if args.list:
        for repo, name, size, small in items:
            print(f"{size / 1e9:8.2f} GB  {repo}/{name}")
        print(f"合计 {total / 1e9:.2f} GB -> {args.dest}")
        return 0

    log(f"目标 {args.dest}，{len(items)} 个文件，共 {total / 1e9:.2f} GB，端点 {args.endpoint}")
    failed = []
    for repo, name, size, small in items:
        if not fetch_file(args.endpoint, repo, name, size, args.dest, args.workers,
                          args.chunk_mb << 20, bool(small)):
            failed.append(name)
    if failed:
        log(f"有 {len(failed)} 个文件未完成: {', '.join(failed)}；重跑本脚本可续传")
        return 1
    log("全部完成")
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    raise SystemExit(main())
