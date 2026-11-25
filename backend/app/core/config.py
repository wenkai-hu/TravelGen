# -*- coding: utf-8 -*-
"""全局配置与路径常量（单一事实来源）。

所有模块需要的仓库根目录、资源目录、配置路径都从这里取，
避免各处各自用 ``__file__`` 反推相对路径导致的层级耦合。
"""
from __future__ import annotations

import json
import os
from pathlib import Path

# config.py 位于 backend/app/core/ 下，往上三级即仓库根目录（TravelGen-main）。
REPO = Path(__file__).resolve().parents[3]

ASSET_ROOT = REPO / "assets"
CONFIG_PATH = REPO / "experiments" / "config.json"
RESULTS_DIR = REPO / "experiments" / "results" / "05_pipeline"


def db_async_url() -> str:
    """MySQL 异步连接串。优先读环境变量，其次读 experiments/config.json。"""
    url = os.environ.get("TRAVELGEN_DB_URL", "")
    if url:
        return url
    if not CONFIG_PATH.exists():
        raise RuntimeError(f"{CONFIG_PATH} 不存在，无法读取数据库连接串")
    cfg = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    url = (cfg.get("db") or {}).get("async_url", "")
    if not url:
        raise RuntimeError(
            f"{CONFIG_PATH} 缺少 db.async_url（如 mysql+aiomysql://root:***@localhost:3306/travelgen）"
        )
    return url


def dev_flags() -> dict:
    """本地开发开关：读 experiments/config.json 的 ``dev`` 段。

    用途是让同一份代码在本地调试时放宽约束（例如免邀请码注册、关闭登录限流），
    而生产环境保持严格。**读取失败或没有 dev 段时一律返回空 dict**，即安全默认。

    示例（本地 experiments/config.json）::

        "dev": {"require_invite": false, "rate_limit": false}
    """
    try:
        if not CONFIG_PATH.exists():
            return {}
        cfg = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
        dev = cfg.get("dev") or {}
        return dev if isinstance(dev, dict) else {}
    except (OSError, ValueError):
        return {}
