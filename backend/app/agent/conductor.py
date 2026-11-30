# -*- coding: utf-8 -*-
"""统一编排循环（orchestrator）：任意阶段的一句话进来，模型在跨阶段工具面上决策并行动。

与 loop.py（阶段①）的区别：项目已存在，工具面扩展到「读状态/改卡/回退/推进/重做下游」，
每轮注入状态摘要。事件流与 loop.py 基本一致，新增 card_updated / rollback / references / stage。

两条核心约束（都是线上事故换来的）：

1. 阶段以服务端项目状态为准（state.resolve_step）。前端 step 只是「用户眼前停在哪张卡」；
   改文案/改骨架会让下游分镜、镜头、成片作废，但前端 step 还停在旧阶段。之前 conductor
   相信这个旧 step，于是用户说完「再合成」后 advance 只回一句「当前阶段不可推进」。
2. 花钱/耗时动作必须有明确意图。第一次被拦先把「该怎么做」回填给模型让它自我纠正
   （改调 search_references / rebuild_storyboard / 先问用户），第二次还硬推才结束本轮。
"""
from __future__ import annotations

import json

from ..pipeline import model_client
from . import prompts, state, tools_v2
from .references import run_reference_search
from .streaming import stream_chat_events

MAX_STEPS = 12

# 明确的推进意图：「继续 / 确认 / 开始生成」这类。不做单字子串硬匹配 —— 中文里
# 「行」会出现在「不行/行不通」、「好」会出现在「不好」里，所以单字只认整句。
PROCEED_HINTS = (
    "继续", "开始", "生成", "确认", "就这样", "就按", "可以", "好的", "接着",
    "推进", "下一步", "往下", "做吧", "来吧", "合成", "成片", "没问题",
    "ok", "go", "yes", "proceed",
)
PROCEED_EXACT = {"行", "行吧", "好", "好吧", "嗯", "嗯嗯", "对", "对的", "可以了", "okay"}
# 否定/犹豫：出现这些就不是在确认推进（"先不""不用""等等"…）
PROCEED_NEGATIVE = (
    "不生成", "不继续", "先不", "先别", "暂不", "暂时别", "别急", "不用", "不要",
    "不行", "不对", "不好", "不可以", "不能", "等一下", "等等", "还没",
)
# 「找图 / 换图 / 改卡 / 回退」类请求：都不是推进到下一步。
NOT_PROCEED_HINTS = (
    "再找", "再搜", "重新找", "重新搜", "重搜", "补搜", "找一下", "搜一下", "搜图",
    "换图", "换一", "换几张", "换批", "别的图", "更多图", "改一下", "改成",
    "回退", "回到", "重做", "重来",
)
# 「就用这些继续 / 别再找了」：选图不全时用户明确接受现状，允许放行。
FORCE_PROCEED_HINTS = (
    "就用", "不用找", "不用再找", "不找了", "不搜了", "没图也行",
    "少一张也", "缺一张也", "就这样继续",
)
# 「重新找图」意图：阶段 3 里这类话的语义是补搜/换图，绝不是「推进」。
SEARCH_INTENT_HINTS = (
    "再找", "再搜", "重新找", "重新搜", "重搜", "补搜", "找一下", "搜一下",
    "找图", "搜图", "换图", "换一", "换几张", "换批", "别的图", "更多图",
    "没有图", "没图", "找不到图", "缺图",
)
# 真正执行起来耗时/花钱（或会推过一道确认）的阶段：必须有明确推进意图才执行。
# 2=按骨架检索实景图 3=逐图 VLM 理解+写文案 4=重新拆分镜 6=生成镜头 7/8=合成成片
PROCEED_REQUIRED_STEPS = {2, 3, 4, 6, 7, 8}

# 被闸门拦下、模型第二次仍硬推时的收尾话术（按阶段说清楚缺什么）。
PROPOSAL_TEXTS = {
    2: "先不往下走：骨架确认后我就按镜头去搜实景图。你看一眼骨架，"
       "确认就回我「确认骨架」或点卡片上的按钮。",
    3: "先不推进到文案：参考图这一步还没得到你的确认。想重新找图的话回我「重新搜一下」"
       "（也可以说只搜哪个镜头）；要按现在这些图继续，就点卡片上的「确认参考图」。",
    4: "先不重新拆分镜：这一步会重新生成分镜，确认后就往下走。"
       "要重新拆分镜回我「确认文案」或「重新拆分镜」。",
    6: "这一步要开始生成镜头（耗时且可能产生费用），我先不擅自执行。"
       "确认的话回我一句「继续生成」，或直接点卡片上的确认按钮。",
    7: "这一步要合成最终成片（耗时），我先不擅自执行。确认的话回我「继续合成」。",
    8: "已经出过成片了。要按最新音色/配乐重新合成，请明确说「重新合成成片」。",
}


def _is_proceed(text: str) -> bool:
    """用户这句话是否包含明确的推进意图。"""
    t = (text or "").strip().lower()
    if not t:
        return False
    if any(h in t for h in NOT_PROCEED_HINTS):
        return False
    if any(h in t for h in PROCEED_NEGATIVE):
        return False
    if any(h in t for h in PROCEED_HINTS):
        return True
    return t.strip(" \t\r\n。！？!?.，,、~～") in PROCEED_EXACT


def _is_force_proceed(text: str) -> bool:
    """用户是否明确表示「就用现有这些继续 / 别再找了」。"""
    t = (text or "").strip().lower()
    return bool(t) and any(h in t for h in FORCE_PROCEED_HINTS)


def _is_search_intent(text: str) -> bool:
    """用户这句话是不是在让你重新找参考图（补搜 / 换图）。"""
    t = (text or "").strip().lower()
    return bool(t) and any(h in t for h in SEARCH_INTENT_HINTS)


def _costly_reason(stage: int) -> str:
    return ("用户这句话不是明确的推进/生成意图，不能直接执行这个耗时动作。"
            "如果用户是在要求重新找图/换图，请调用 search_references；"
            "如果是上游改动导致下游作废需要重做，先用 rebuild_storyboard；"
            "否则先用一句文字向用户确认这一步是否继续。")


async def run_agent_chat(provider, project, message: str, step: int, history):
    """编排一次对话回合。history 是本次消息之前的可见对话 [{role, content}]。"""
    if provider is None:
        yield {"type": "answer",
               "text": "（demo 模式）当前没有可用的编排模型配置，无法执行这一步。"}
        yield {"type": "done", "status": "awaiting_input"}
        return

    # 前端 step 只是界面现场；真实阶段以项目状态为准（改文案后前端可能还停在旧步骤）。
    stage = state.resolve_step(project, step)
    if stage != step:
        yield {"type": "stage", "step": stage, "status": project.status}

    digest = state.build_digest(project, step)
    msgs = [{"role": "system", "content": prompts.build_conductor_system(digest)}]
    for m in (history or []):
        role = m.get("role")
        content = m.get("content")
        if role in ("user", "assistant") and content:
            msgs.append({"role": role, "content": content})
    msgs.append({"role": "user", "content": message})

    proceed = _is_proceed(message)
    force = _is_force_proceed(message)
    search_intent = _is_search_intent(message)
    # 本轮已经拦过一次：给模型一次自我纠正的机会，第二次还硬推就不再继续空转。
    blocked_costly = 0

    for _ in range(MAX_STEPS):
        message_obj = None
        content_parts: list[str] = []
        streamed = False
        try:
            async for ev_type, payload in stream_chat_events(
                    provider, msgs, tools_v2.chat_tools(), content_parts=content_parts):
                if ev_type == "final":
                    message_obj = payload
                    continue
                streamed = True
                if ev_type == "thinking":
                    yield {"type": "thinking", "text": payload}
                else:
                    yield {"type": ev_type}
        except Exception as exc:  # noqa: BLE001
            if not streamed:
                yield {"type": "error", "message": f"模型调用失败：{type(exc).__name__}"}
                yield {"type": "done", "status": "failed"}
                return
            message_obj = {"role": "assistant", "content": "".join(content_parts)}

        if streamed:
            yield {"type": "thinking_end"}

        if message_obj is None:
            yield {"type": "error", "message": "模型调用失败，请稍后重试"}
            yield {"type": "done", "status": "failed"}
            return

        content = (message_obj.get("content") or "").strip()
        tool_calls = message_obj.get("tool_calls") or []

        if not tool_calls:
            # 这一轮没有工具调用：刚流出的其实是最终答复，从思考块挪到正文。
            yield {"type": "promote_answer", "text": content}
            # 兜底：阶段 3 用户明确要求重新找图，但模型只回了一句「好的，我再找找」
            # 却没调工具 —— 直接执行补搜，别让「再找一下」只换来一句话。
            if stage == 3 and search_intent and not force:
                try:
                    async for ev in run_reference_search(project, provider):
                        yield ev
                except Exception as exc:  # noqa: BLE001
                    yield {"type": "error",
                           "message": f"重新检索实景图失败：{type(exc).__name__}"}
                    yield {"type": "done", "status": "awaiting_reference_confirm"}
                return
            yield {"type": "done", "status": "awaiting_input"}
            return

        msgs.append({"role": "assistant", "content": content or None, "tool_calls": tool_calls})

        terminal = None
        for tc in tool_calls:
            fn = tc.get("function") or {}
            name = fn.get("name", "")
            try:
                args = json.loads(fn.get("arguments") or "{}")
            except json.JSONDecodeError:
                args = {}
            yield {"type": "tool_call", "name": name, "arguments": args}

            if name == "search_references":
                # 「再找一下图」的正确动作：只更新选图卡，不推进阶段。
                shot_index = args.get("shot_index")
                summary = (f"重新检索镜头 {shot_index} 的实景图"
                           if shot_index is not None else "重新检索缺失的实景图")
                yield {"type": "tool_result", "name": name, "ok": True,
                       "summary": summary}
                try:
                    async for ev in run_reference_search(
                            project, provider, shot_index=shot_index):
                        yield ev
                except Exception as exc:  # noqa: BLE001
                    yield {"type": "error",
                           "message": f"重新检索实景图失败：{type(exc).__name__}"}
                    yield {"type": "done", "status": "awaiting_reference_confirm"}
                return

            # 阶段 3：用户明确在找图/换图时，advance 改为「只重新检索参考图」。
            if name == "advance" and stage == 3 and search_intent and not force:
                yield {"type": "tool_result", "name": name, "ok": True,
                       "summary": "用户要重新找图，已改为重新检索参考图"}
                msgs.append({
                    "role": "tool", "tool_call_id": tc.get("id", ""), "name": name,
                    "content": json.dumps({
                        "redirected": "search_references",
                        "note": "用户这句话是在要求重新找图，已改为重新检索参考图；"
                                "这只更新选图卡，不会推进到下一步。",
                    }, ensure_ascii=False),
                })
                try:
                    async for ev in run_reference_search(project, provider):
                        yield ev
                except Exception as exc:  # noqa: BLE001
                    yield {"type": "error",
                           "message": f"重新检索实景图失败：{type(exc).__name__}"}
                    yield {"type": "done", "status": "awaiting_reference_confirm"}
                return

            # 花钱/耗时动作：没有明确意图时先不执行，把正确做法回填给模型。
            # 例外 1：阶段 2 用户说「去找图」时 advance 就是「确认骨架 → 搜图」。
            # 例外 2：阶段 8 已经出过成片，必须明确「重新合成」才重烧一次合成。
            allowed_by_search = name == "advance" and stage == 2 and search_intent
            needs_explicit = {
                "advance": stage in PROCEED_REQUIRED_STEPS,
                "generate_segments": True,
                "compose_video": True,
            }.get(name, False)
            if name == "compose_video" and stage >= 8 and not (force or tools_v2.wants_recompose(message)):
                needs_explicit = True
            if needs_explicit and not (proceed or force or allowed_by_search):
                blocked_costly += 1
                if blocked_costly == 1:
                    yield {"type": "tool_result", "name": name, "ok": False,
                           "summary": "没有明确的推进意图，需要先向用户确认"}
                    msgs.append({
                        "role": "tool", "tool_call_id": tc.get("id", ""), "name": name,
                        "content": json.dumps({
                            "blocked": True,
                            "reason": _costly_reason(stage),
                        }, ensure_ascii=False),
                    })
                    continue
                yield {"type": "tool_result", "name": name, "ok": True,
                       "summary": "需要用户确认后再执行"}
                terminal = ("proposed", None)
                continue

            if name == "rebuild_storyboard":
                reason = tools_v2.rebuild_blocker(project)
                if reason:
                    yield {"type": "tool_result", "name": name, "ok": False,
                           "summary": reason}
                    msgs.append({"role": "tool", "tool_call_id": tc.get("id", ""),
                                 "name": name,
                                 "content": json.dumps({"blocked": reason},
                                                       ensure_ascii=False)})
                    continue
                yield {"type": "tool_result", "name": name, "ok": True,
                       "summary": "重新拆分镜"}
                async for ev in tools_v2.run_rebuild_storyboard(project, provider):
                    yield ev
                return

            if name == "generate_segments":
                reason = tools_v2.generate_blocker(project, message)
                if reason:
                    yield {"type": "tool_result", "name": name, "ok": False,
                           "summary": reason}
                    msgs.append({"role": "tool", "tool_call_id": tc.get("id", ""),
                                 "name": name,
                                 "content": json.dumps({"blocked": reason},
                                                       ensure_ascii=False)})
                    continue
                yield {"type": "tool_result", "name": name, "ok": True,
                       "summary": "生成/重新生成镜头"}
                async for ev in tools_v2.run_generate_segments(project, provider, message):
                    yield ev
                return

            if name == "compose_video":
                reason = tools_v2.compose_blocker(project)
                if reason:
                    yield {"type": "tool_result", "name": name, "ok": False,
                           "summary": reason}
                    msgs.append({"role": "tool", "tool_call_id": tc.get("id", ""),
                                 "name": name,
                                 "content": json.dumps({"blocked": reason},
                                                       ensure_ascii=False)})
                    continue
                yield {"type": "tool_result", "name": name, "ok": True,
                       "summary": "合成/重新合成成片"}
                async for ev in tools_v2.run_compose_video(project, provider):
                    yield ev
                return

            if name == "advance":
                yield {"type": "tool_result", "name": name, "ok": True,
                       "summary": "推进到下一步"}
                async for ev in tools_v2.run_advance(project, provider, stage, message):
                    yield ev
                return  # 推进的委托函数已发出最终 done

            try:
                result, events, term_status, fields = await tools_v2.exec_fast_async(
                    project, name, args, stage)
                ok = True
            except Exception as exc:  # noqa: BLE001
                result, events, term_status, fields = {"error": str(exc)}, [], "awaiting_input", None
                ok = False

            yield {"type": "tool_result", "name": name, "ok": ok,
                   "summary": tools_v2.summarize(name, result, ok)}
            msgs.append({"role": "tool", "tool_call_id": tc.get("id", ""),
                         "name": name, "content": json.dumps(result, ensure_ascii=False)})

            for ev in events:
                yield ev

            # 改卡/回退会改变真实阶段：立刻纠正前端 step，别让它继续停在旧卡片上。
            new_stage = state.resolve_step(project, stage)
            if new_stage != stage:
                stage = new_stage
                yield {"type": "stage", "step": stage, "status": project.status}

            if term_status:
                terminal = (term_status, fields)

        if terminal:
            status, fields = terminal
            if status == "proposed":
                yield {"type": "answer", "text": PROPOSAL_TEXTS.get(
                    stage, "这一步耗时且可能产生费用，我先不擅自执行；确认的话回我「继续」。")}
                yield {"type": "done", "status": "awaiting_input"}
            else:
                yield {"type": "done", "status": status, "fields": fields or {}}
            return

    yield {"type": "error", "message": "思考步骤过多，已自动结束，请继续补充"}
    yield {"type": "done", "status": "awaiting_input"}
