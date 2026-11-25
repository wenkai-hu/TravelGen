# -*- coding: utf-8 -*-
"""邀请码管理 CLI：生成 / 列出 / 作废。数据库里只存哈希，明文只在生成时打印一次。

用法（在 backend/ 目录下运行）：
    python manage_invites.py new [数量] [--note 说明] [--max-uses N] [--days D]
    python manage_invites.py list
    python manage_invites.py revoke <明文邀请码>

示例：
    python manage_invites.py new 5 --note 内测 --max-uses 1 --days 30
"""
from __future__ import annotations

import argparse
import asyncio
import secrets
from datetime import timedelta

from sqlalchemy import select

from app.core.security import hash_invite_code
from app.db.models import InviteCode, utcnow
from app.db.session import SessionLocal, engine, init_db


def _new_code() -> str:
    # 12 位大写十六进制（48 bit 熵），加 TG- 前缀便于识别
    return "TG-" + secrets.token_hex(6).upper()


async def cmd_new(args: argparse.Namespace) -> None:
    await init_db()
    codes: list[str] = []
    async with SessionLocal() as db:
        for _ in range(args.count):
            plain = _new_code()
            expires_at = utcnow() + timedelta(days=args.days) if args.days else None
            db.add(InviteCode(
                code_hash=hash_invite_code(plain),
                note=args.note or "",
                max_uses=args.max_uses,
                expires_at=expires_at,
            ))
            codes.append(plain)
        await db.commit()
    print(f"已生成 {len(codes)} 个邀请码（明文只显示这一次，请立即抄送）：")
    for code in codes:
        print("  " + code)
    if args.days:
        print(f"有效期：{args.days} 天")
    print(f"每个可用次数：{args.max_uses}")


async def cmd_list(args: argparse.Namespace) -> None:
    await init_db()
    async with SessionLocal() as db:
        rows = (await db.execute(select(InviteCode).order_by(InviteCode.id.desc()))).scalars().all()
    if not rows:
        print("暂无邀请码。")
        return
    print(f"{'id':>4}  {'note':<20} {'用量':>7} {'期限':>22}  创建时间")
    for r in rows:
        expires = r.expires_at.strftime("%Y-%m-%d %H:%M") if r.expires_at else "永久"
        created = r.created_at.strftime("%Y-%m-%d %H:%M") if r.created_at else "-"
        print(f"{r.id:>4}  {r.note[:20]:<20} {r.used_count:>3}/{r.max_uses:<3} {expires:>22}  {created}")


async def cmd_revoke(args: argparse.Namespace) -> None:
    await init_db()
    code = args.code.strip()
    async with SessionLocal() as db:
        row = await db.scalar(select(InviteCode).where(InviteCode.code_hash == hash_invite_code(code)))
        if row is None:
            print("未找到该邀请码。")
            return
        await db.delete(row)
        await db.commit()
    print("已作废该邀请码。")


def main() -> None:
    parser = argparse.ArgumentParser(description="TravelGen 邀请码管理")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_new = sub.add_parser("new", help="生成邀请码")
    p_new.add_argument("count", nargs="?", type=int, default=1, help="生成数量（默认 1）")
    p_new.add_argument("--note", default="", help="用途备注")
    p_new.add_argument("--max-uses", type=int, default=1, help="每个邀请码可用次数（默认 1）")
    p_new.add_argument("--days", type=int, default=0, help="有效天数（默认永久）")
    p_new.set_defaults(func=cmd_new)

    p_list = sub.add_parser("list", help="列出邀请码（只显示用量统计，不显示明文）")
    p_list.set_defaults(func=cmd_list)

    p_revoke = sub.add_parser("revoke", help="作废一个邀请码")
    p_revoke.add_argument("code", help="明文邀请码")
    p_revoke.set_defaults(func=cmd_revoke)

    args = parser.parse_args()

    async def _run():
        await args.func(args)
        await engine.dispose()

    asyncio.run(_run())


if __name__ == "__main__":
    main()
