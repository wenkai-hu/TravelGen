# -*- coding: utf-8 -*-
"""取样：直接调用工作台生成骨架的函数（runner.generate_brief），统计大纲段数 vs 镜头数。"""
from __future__ import annotations

import asyncio
import os
import sys

BACKEND = os.path.abspath(os.path.dirname(__file__))
if BACKEND not in sys.path:
    sys.path.insert(0, BACKEND)

from app.domain import project as P  # noqa: E402
from app.pipeline import validate as v  # noqa: E402
from app.services import workflow  # noqa: E402


def make_project(duration, pid):
    return P.Project(pid, {
        "city": "嘉兴", "location": "乌镇", "scene_type": "景区推荐",
        "theme": "乌镇夜游，一盏灯里的江南", "audience": "18-35岁年轻游客",
        "style": "国风古韵", "duration_s": duration, "aspect_ratio": "9:16",
        "resolution": "1080p", "video_model": "seedance-2.5", "description": "",
        "assets": [], "mode": "story", "language": "中文",
    }, username="probe")


async def sample(duration, runs):
    min_s = max(1, -(-duration // 15))
    max_s = max(min_s, v.max_useful_references(duration))
    print(f"\n{'='*56}")
    print(f"时长 {duration}s —— Planner 约束：大纲 3-5 段，镜头 {min_s}-{max_s} 个")
    print(f"{'='*56}")
    unequal = 0
    pairs = []
    bad_json = 0
    for i in range(1, runs + 1):
        p = make_project(duration, f"p_probe_{duration}_{i}")
        # 这就是工作台 _run_plan_brief 内部调用的同一个函数；
        # Planner 偶尔返回坏 JSON（无重试），这里重试以拿到干净样本
        for attempt in range(3):
            try:
                await workflow.runner.generate_brief(p)
                break
            except Exception as exc:  # noqa: BLE001
                if attempt == 2:
                    bad_json += 1
                    print(f"  第 {i} 次：失败（{str(exc)[:60]}）")
                    break
        outline = (p.planning or {}).get("outline") or []
        shots = (p.planning or {}).get("shot_wishlist") or []
        if not outline or not shots:
            continue
        pair = (len(outline), len(shots))
        pairs.append(pair)
        flag = "" if len(outline) == len(shots) else "  ← 不相等"
        if len(outline) != len(shots):
            unequal += 1
        print(f"  第 {i} 次：大纲 {len(outline)} 段 / 镜头 {len(shots)} 个"
              f"（段落时长 {[o.get('duration_s') for o in outline]}）{flag}")
    print(f"\n  统计：{len(pairs)} 个有效样本，{unequal} 个不相等；样本 {pairs}"
          + (f"；{bad_json} 次 JSON 非法" if bad_json else ""))
    return unequal, pairs


async def main():
    if workflow.runner.kimi is None:
        print("没有文本模型 provider，无法取样")
        return 2
    total_unequal = 0
    _, p60 = await sample(60, 5)
    _, p30 = await sample(30, 3)
    total_unequal = sum(1 for a, b in p60 + p30 if a != b)
    print(f"\n{'='*56}")
    print(f"结论：共 {len(p60)+len(p30)} 个样本，{total_unequal} 个「大纲段数 ≠ 镜头数」")
    if total_unequal:
        print("      → 工作台同样会出现不相等，这是 LLM 输出的波动，不是 agent 引入的问题")
    else:
        print("      → 本次取样全部相等，但不代表代码有对齐约束")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
