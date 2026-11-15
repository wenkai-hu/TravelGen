#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把本地下好的 LTX 权重推到 Mac（sftp reput，断点续传上传）。

配合 fetch_ltx_models.py 使用：可以一边下一边推，只推已经完整的文件。
远端目录固定为 ~/zisu/hwk/models/<repo名>/。

用法：
  python model_train/push_models_to_mac.py             # 循环推，直到全部推完
  python model_train/push_models_to_mac.py --once      # 只跑一轮
"""
import argparse
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fetch_ltx_models import DEFAULT_DEST, MANIFEST, REPO, log  # noqa: E402

HOST = "macsuper@100.64.110.46"
PORT = "2202"
REMOTE_ROOT = "/Users/macsuper/zisu/hwk/models"


def remote_size(remote):
    proc = subprocess.run(
        ["ssh", "-p", PORT, "-o", "ConnectTimeout=20", "-o", "BatchMode=yes", HOST,
         f"stat -f%z '{remote}' 2>/dev/null || echo 0"],
        capture_output=True, text=True,
    )
    try:
        return int(proc.stdout.strip() or 0)
    except ValueError:
        return 0


def push(local, remote):
    remote_dir = remote.rsplit("/", 1)[0]
    setup = subprocess.run(
        ["ssh", "-p", PORT, "-o", "ConnectTimeout=20", "-o", "BatchMode=yes", HOST,
         f"mkdir -p '{remote_dir}'"],
        capture_output=True, text=True,
    )
    if setup.returncode != 0:
        log(f"建目录失败: {setup.stderr.strip()}")
        return False
    # Windows 本地的反斜杠会被 sftp 当转义吃掉，统一用正斜杠绝对路径；
    # 远端不存在时 reput 会先 stat 失败，所以新文件用 put，续传才用 reput。
    cmd = "put" if remote_size(remote) == 0 else "reput"
    proc = subprocess.run(
        ["sftp", "-b", "-", "-P", PORT, "-o", "ConnectTimeout=20", HOST],
        input=f"{cmd} {Path(local).resolve().as_posix()} {remote}\n",
        text=True, capture_output=True,
    )
    if proc.returncode != 0:
        log(f"推送失败 {local.name}: {proc.stderr.strip()[:200]}")
        return False
    return True


def round_once(dest, only_size):
    pending = 0
    for repo, name, size, _small in MANIFEST:
        local = dest / repo.split("/")[-1] / name
        remote = f"{REMOTE_ROOT}/{repo.split('/')[-1]}/{name}"
        if not (local.is_file() and local.stat().st_size == size):
            pending += 1
            continue
        have = remote_size(remote)
        if have == size:
            continue
        log(f"推送 {name}（远端已有 {have / 1e6:.0f}/{size / 1e6:.0f} MB）")
        push(local, remote)
        have = remote_size(remote)
        if have != size:
            log(f"未完成 {name}（{have / 1e6:.0f}/{size / 1e6:.0f} MB），下一轮续传")
            pending += 1
    return pending


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--dest", type=Path, default=DEFAULT_DEST)
    ap.add_argument("--once", action="store_true")
    ap.add_argument("--interval", type=int, default=120, help="两轮之间的等待秒数")
    args = ap.parse_args(argv)

    while True:
        pending = round_once(args.dest, None)
        log(f"本轮结束，未完成 {pending} 个文件")
        if pending == 0:
            log("全部已推送")
            return 0
        if args.once:
            return 1
        time.sleep(args.interval)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    raise SystemExit(main())
