#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""服务器运维监控：磁盘空间 + 内存占用，超阈值告警。

设计原则：**只监控，不删除任何东西**。空间真的不够时由人来决定删什么。

用法：
    python ops_monitor.py              # 静默检查（cron 用，只在状态变化时输出）
    python ops_monitor.py --report     # 打印完整报告（人工排查用）
    python ops_monitor.py --force-alert # 强制发一次告警（测试 webhook 用）

阈值可通过环境变量覆盖（写在 /www/travelgen/.env）：
    TRAVELGEN_DISK_WARN=75     磁盘使用率警告线（%）
    TRAVELGEN_DISK_CRIT=85     磁盘使用率严重线（%）
    TRAVELGEN_MEM_WARN=80      内存使用率警告线（%）
    TRAVELGEN_MEM_CRIT=90      内存使用率严重线（%）
    TRAVELGEN_ALERT_WEBHOOK    企业微信/钉钉群机器人 webhook（可选，不填就只写日志）

告警策略：只在「严重程度升级」时发一次，避免每 6 小时刷屏；
持续处于严重状态时每 24 小时补发一次提醒。
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

APP = Path("/www/travelgen")
ASSETS = APP / "assets"
STATE_FILE = Path("/var/lib/travelgen/monitor-state.json")
LOG_FILE = Path("/var/log/travelgen-monitor.log")

SEVERITY_RANK = {"ok": 0, "warn": 1, "crit": 2}
SEVERITY_LABEL = {"ok": "正常", "warn": "警告", "crit": "严重"}


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, "") or default)
    except ValueError:
        return default


def _dir_size_mb(path: Path) -> float:
    """递归统计目录体积（MB）。目录不存在返回 0。"""
    if not path.is_dir():
        return 0.0
    total = 0
    try:
        for entry in path.rglob("*"):
            if entry.is_file():
                try:
                    total += entry.stat().st_size
                except OSError:
                    pass
    except OSError:
        pass
    return total / 1024 / 1024


def _mem() -> tuple[float, float, float]:
    """返回 (总内存MB, 已用MB, 使用率%)。已用 = total - available（含缓存回收后的真实可用口径）。"""
    try:
        with open("/proc/meminfo", encoding="utf-8") as f:
            info = {}
            for line in f:
                key, _, rest = line.partition(":")
                info[key] = int(rest.strip().split()[0])  # kB
        total = info["MemTotal"] / 1024
        available = info.get("MemAvailable", info.get("MemFree", 0)) / 1024
        used = total - available
        pct = used / total * 100 if total else 0
        return total, used, pct
    except (OSError, KeyError, ValueError):
        return 0.0, 0.0, 0.0


def _swap() -> tuple[float, float]:
    try:
        with open("/proc/meminfo", encoding="utf-8") as f:
            info = {}
            for line in f:
                key, _, rest = line.partition(":")
                info[key] = int(rest.strip().split()[0])
        total = info.get("SwapTotal", 0) / 1024
        free = info.get("SwapFree", 0) / 1024
        return total, total - free
    except (OSError, KeyError, ValueError):
        return 0.0, 0.0


def _service_active(name: str) -> bool:
    try:
        out = subprocess.run(["systemctl", "is-active", name],
                             capture_output=True, text=True, timeout=10)
        return out.stdout.strip() == "active"
    except (OSError, subprocess.SubprocessError):
        return False


def collect() -> dict:
    usage = shutil.disk_usage("/")
    disk_pct = usage.used / usage.total * 100 if usage.total else 0
    mem_total, mem_used, mem_pct = _mem()
    swap_total, swap_used = _swap()

    assets_detail = {}
    for sub in ("videos", "renders", "references", "media"):
        assets_detail[sub] = round(_dir_size_mb(ASSETS / sub), 1)

    return {
        "ts": time.strftime("%Y-%m-%d %H:%M:%S"),
        "disk": {
            "total_gb": round(usage.total / 1024 ** 3, 1),
            "used_gb": round(usage.used / 1024 ** 3, 1),
            "free_gb": round(usage.free / 1024 ** 3, 1),
            "pct": round(disk_pct, 1),
        },
        "mem": {
            "total_mb": round(mem_total),
            "used_mb": round(mem_used),
            "pct": round(mem_pct, 1),
            "swap_total_mb": round(swap_total),
            "swap_used_mb": round(swap_used),
        },
        "assets_mb": assets_detail,
        "assets_total_mb": round(sum(assets_detail.values()), 1),
        "services": {s: _service_active(s) for s in ("travelgen", "nginx", "mariadb", "php-fpm")},
    }


def evaluate(data: dict) -> tuple[str, list[str]]:
    """返回 (总体严重程度, 问题描述列表)。"""
    dwarn = _env_int("TRAVELGEN_DISK_WARN", 75)
    dcrit = _env_int("TRAVELGEN_DISK_CRIT", 85)
    mwarn = _env_int("TRAVELGEN_MEM_WARN", 80)
    mcrit = _env_int("TRAVELGEN_MEM_CRIT", 90)

    severity = "ok"
    problems: list[str] = []

    def bump(level: str) -> None:
        nonlocal severity
        if SEVERITY_RANK[level] > SEVERITY_RANK[severity]:
            severity = level

    d = data["disk"]["pct"]
    if d >= dcrit:
        bump("crit")
        problems.append(f"磁盘使用率 {d}%（≥{dcrit}%），仅剩 {data['disk']['free_gb']} GB")
    elif d >= dwarn:
        bump("warn")
        problems.append(f"磁盘使用率 {d}%（≥{dwarn}%），剩余 {data['disk']['free_gb']} GB")

    m = data["mem"]["pct"]
    if m >= mcrit:
        bump("crit")
        problems.append(f"内存使用率 {m}%（≥{mcrit}%），可能触发 OOM")
    elif m >= mwarn:
        bump("warn")
        problems.append(f"内存使用率 {m}%（≥{mwarn}%）")

    for name, active in data["services"].items():
        if not active:
            bump("crit")
            problems.append(f"服务 {name} 未运行")

    return severity, problems


def format_report(data: dict, severity: str, problems: list[str]) -> str:
    d, m = data["disk"], data["mem"]
    lines = [
        f"[{data['ts']}] 状态: {SEVERITY_LABEL[severity]}",
        f"  磁盘: {d['used_gb']}/{d['total_gb']} GB ({d['pct']}%)，剩余 {d['free_gb']} GB",
        f"  内存: {m['used_mb']}/{m['total_mb']} MB ({m['pct']}%)，"
        f"swap {m['swap_used_mb']}/{m['swap_total_mb']} MB",
        f"  素材: 合计 {data['assets_total_mb']} MB "
        f"(视频 {data['assets_mb']['videos']} / 成片 {data['assets_mb']['renders']} / "
        f"参考图 {data['assets_mb']['references']} / 曲库 {data['assets_mb']['media']})",
        "  服务: " + "  ".join(f"{k}={'up' if v else 'DOWN'}" for k, v in data["services"].items()),
    ]
    if problems:
        lines.append("  问题:")
        lines.extend(f"    - {p}" for p in problems)
    return "\n".join(lines)


def load_state() -> dict:
    try:
        return json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def save_state(state: dict) -> None:
    try:
        STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
        STATE_FILE.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
    except OSError:
        pass


def send_webhook(url: str, text: str) -> bool:
    """发到企业微信/钉钉群机器人（通用 text 消息格式）。"""
    if not url:
        return False
    payload = json.dumps({"msgtype": "text", "text": {"content": text}},
                         ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=payload,
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return 200 <= resp.status < 300
    except (urllib.error.URLError, OSError):
        return False


def log(text: str) -> None:
    try:
        LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
        with LOG_FILE.open("a", encoding="utf-8") as f:
            f.write(text + "\n")
    except OSError:
        pass


def main() -> int:
    argv = sys.argv[1:]
    if "--report" in argv:
        data = collect()
        severity, problems = evaluate(data)
        print(format_report(data, severity, problems))
        return 0

    data = collect()
    severity, problems = evaluate(data)
    report = format_report(data, severity, problems)

    force = "--force-alert" in argv
    state = load_state()
    prev = state.get("severity", "ok")
    last_alert = state.get("last_alert_ts", 0)

    should_alert = force or SEVERITY_RANK[severity] > SEVERITY_RANK[prev]
    # 持续严重时每 24h 补发一次
    if not should_alert and severity == "crit" and time.time() - last_alert > 86400:
        should_alert = True

    if force or (should_alert and severity != "ok"):
        log(report)
        webhook = os.environ.get("TRAVELGEN_ALERT_WEBHOOK", "").strip()
        if webhook:
            send_webhook(webhook, "TravelGen 服务器告警\n" + report)
        print(report)
        state["last_alert_ts"] = time.time()
    elif severity != prev:
        # 恢复也记一笔
        log(report)
        print(report)

    state["severity"] = severity
    state["last_check_ts"] = time.time()
    save_state(state)
    return 0


if __name__ == "__main__":
    sys.exit(main())
