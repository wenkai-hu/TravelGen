#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""定期清理过期视频/音频/图片资产：删文件 + 硬删记录，回收磁盘。

安全策略（保守）：
- 只清理「软删项目」的资产，以及「软删资产」本身，且软删时间超过宽限期才动手；
- 活跃项目的一切资产一律不动；
- 图片素材库只清理「软删的图片」，系统共享图（user_id 为 NULL）不参与软删，
  个人/机构图库删图后会连物理文件一起回收。
用法（cron 里已 source .env）：
    python cleanup_assets.py [--days 7]
"""
from __future__ import annotations

import argparse
import asyncio
import os
from datetime import timedelta

from sqlalchemy import select

from app.core.config import ASSET_ROOT
from app.db.models import AssetRecord, ImageRecord, ProjectRecord, utcnow
from app.db.session import SessionLocal, engine


def _remove_file(storage_key: str | None) -> int:
    if not storage_key:
        return 0
    path = os.path.normpath(os.path.join(ASSET_ROOT, storage_key))
    # 防路径穿越：必须落在 assets/ 下
    if not path.startswith(os.path.normpath(ASSET_ROOT) + os.sep):
        return 0
    try:
        if os.path.isfile(path):
            size = os.path.getsize(path)
            os.remove(path)
            return size
    except OSError:
        pass
    return 0


async def main(days: int) -> None:
    cutoff = utcnow() - timedelta(days=days)
    freed = 0
    deleted = 0

    async with SessionLocal() as db:
        # 1) 软删项目（超宽限期）→ 其下所有资产一并清理
        dead_projects = (
            await db.execute(
                select(ProjectRecord.id).where(ProjectRecord.deleted_at.isnot(None), ProjectRecord.deleted_at < cutoff)
            )
        ).scalars().all()
        if dead_projects:
            rows = (
                await db.execute(select(AssetRecord).where(AssetRecord.project_id.in_(dead_projects)))
            ).scalars().all()
            for r in rows:
                freed += _remove_file(r.storage_key)
                await db.delete(r)
                deleted += 1

        # 2) 软删的资产本身（超宽限期）
        rows = (
            await db.execute(select(AssetRecord).where(AssetRecord.deleted_at.isnot(None), AssetRecord.deleted_at < cutoff))
        ).scalars().all()
        for r in rows:
            freed += _remove_file(r.storage_key)
            await db.delete(r)
            deleted += 1

        # 3) 软删的图片素材库记录（超宽限期）→ 连物理文件一起回收
        #    注意：一张图片的文件可能被多条记录共用（内容寻址），
        #    所以要先确认没有其他未删除记录还指向同一 storage_key。
        image_rows = (
            await db.execute(select(ImageRecord).where(
                ImageRecord.deleted_at.isnot(None), ImageRecord.deleted_at < cutoff))
        ).scalars().all()
        for r in image_rows:
            still_used = (
                await db.execute(
                    select(ImageRecord.id).where(
                        ImageRecord.storage_key == r.storage_key,
                        ImageRecord.deleted_at.is_(None),
                        ImageRecord.id != r.id,
                    ).limit(1)
                )
            ).scalar()
            if not still_used:
                freed += _remove_file(r.storage_key)
            await db.delete(r)
            deleted += 1

        await db.commit()

    print(f"[cleanup] removed {deleted} records, freed {freed // 1024 // 1024} MB")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--days", type=int, default=7, help="软删宽限期天数（默认 7）")
    args = parser.parse_args()

    async def _run():
        try:
            await main(args.days)
        finally:
            # 显式关闭连接池，否则解释器退出时 aiomysql 会在已关闭的事件循环上收尾并打印报错
            await engine.dispose()

    asyncio.run(_run())
