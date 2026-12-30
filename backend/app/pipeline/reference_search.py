# -*- coding: utf-8 -*-
"""百度千帆景点图片搜索：按镜头需求分别搜图，用户选图前只产生候选，不直接信任为真实地点。

注：图片搜索固定走千帆；豆包搜索（Search Infinity）只做文字信息搜索（见 web_search.py），
不参与搜图。
"""
import hashlib
import json
import os
import threading
import time
import urllib.error
import urllib.request
from typing import Any

from . import model_client


def _extract_images(payload: Any, query: str = "") -> list[dict]:
    """从千帆 references 中提取真实图片 URL，避免把来源网页 URL 当图片。"""
    references = payload.get("references") if isinstance(payload, dict) else []
    if not isinstance(references, list):
        references = []
    found = []

    for reference in references:
        if not isinstance(reference, dict) or reference.get("type") != "image":
            continue
        image = reference.get("image")
        image_url = image.get("url") if isinstance(image, dict) else None
        if isinstance(image_url, str) and image_url.startswith(("http://", "https://")):
            found.append((image_url, reference))

    # 部分结果把相关图片放在网页结果的 web_extensions.images 中。
    if not found:
        for reference in references:
            if not isinstance(reference, dict):
                continue
            extensions = reference.get("web_extensions")
            images = extensions.get("images", []) if isinstance(extensions, dict) else []
            for image in images if isinstance(images, list) else []:
                image_url = image.get("url") if isinstance(image, dict) else None
                if isinstance(image_url, str) and image_url.startswith(("http://", "https://")):
                    found.append((image_url, reference))

    unique, seen = [], set()
    for image_url, reference in found:
        if image_url in seen:
            continue
        seen.add(image_url)
        digest = hashlib.sha256(image_url.encode("utf-8")).hexdigest()[:16]
        unique.append({
            "candidate_id": f"ref_{digest}",
            "query": query,
            "image_url": image_url,
            "title": str(reference.get("title") or reference.get("web_anchor") or "景点图片"),
            "source_page_url": str(reference.get("url") or reference.get("website") or ""),
            "provider": "qianfan_image_search",
        })
    return unique


def _generate_search_keyword(city: str, location: str, theme: str) -> str:
    """地点级搜索词（旧入口保留，兼容）。新流程优先用 shot 的 search_queries。"""
    kimi_provider = model_client.load_config()
    if not kimi_provider:
        return " ".join(part for part in (city, location, theme, "实景 风景") if part)

    prompt = f"""你是一个图片搜索关键词助手。用户想搜索旅游景点图片，请根据以下信息生成一个适合百度图片搜索的关键词，不超过20字，只返回关键词本身。

城市：{city or ''}
景点：{location or ''}
主题：{theme or ''}

要求：
- 必须包含核心景点名称
- 主题如果有意义（不是空泛的词），要融入关键词
- 加上"实景 风景"后缀
- 自然通顺，适合搜索

只返回关键词，不要其他内容。"""

    messages = [{"role": "user", "content": prompt}]
    result = model_client.call_model(kimi_provider, messages, temperature=0.7)
    if result:
        return result.strip()
    return " ".join(part for part in (city, location, theme, "实景 风景") if part)


# 进程内记录当前可用的 Key 下标：某个 Key 额度用尽后自动切到下一个，
# 之后请求直接走新 Key，不再反复打无效请求（服务单进程，模块级状态即可）。
_key_index = 0

# 千帆的 QPS 限制按「账号」计，多 Key 轮换解决不了限流；真正有效的是：
#   ① 请求节流（串行 + 最小间隔）② 429 退避重试。见 _throttle / _request_once。
# 默认最小间隔 1 秒（≈1 QPS），可用 TRAVELGEN_QIANFAN_MIN_INTERVAL 调整；设 0 关闭。
_throttle_lock = threading.Lock()
_last_request_at = 0.0

# 限流（可重试）类提示：QPS / 并发 / 请求过频
_RATE_LIMIT_HINTS = (
    "rate_limit", "ratelimit", "qps", "too many requests", "rate limit",
    "concurrent", "throttl", "限流", "并发", "频繁",
)

# 额度耗尽（换 Key）类提示
_QUOTA_HINTS = (
    "quota", "insufficient", "balance", "arrear", "欠费", "余额",
    "额度", "配额", "daily request limit", "请求量超限",
)

# 认证失败（换 Key）类提示
_AUTH_FAIL_HINTS = (
    "unauthorized", "invalid api key", "authentication", "forbidden",
    "invalid access", "invalid appid", "认证", "鉴权",
)

# 429 退避序列（秒）：QPS 限流通常是瞬时的，等一下就恢复。
_RETRY_DELAYS = (1.0, 2.5, 5.0)


class _KeyUnusable(RuntimeError):
    """当前 Key 不可用（额度耗尽 / 认证失败），应切换到下一个 Key。"""


class _RateLimited(RuntimeError):
    """被 QPS / 并发限流。属瞬时错误，应退避重试；**不能**当成 Key 失效。"""


def _candidate_keys(provider: dict) -> list[str]:
    """取该 provider 可用的 Key 列表（主 Key 在前，备用在后）。"""
    keys = provider.get("api_keys") or []
    if isinstance(keys, str):
        keys = [keys]
    keys = [str(key).strip() for key in keys if str(key).strip()]
    if not keys:
        single = str(provider.get("api_key") or "").strip()
        if single:
            keys = [single]
    return keys


def _classify_error(status, detail: str) -> str:
    """把一次失败归类为 rate_limited / key_unusable / other。

    ⚠️ 必须先判限流再判额度：QPS 类错误的文案里常同时出现 limit / exceed
    （如 ``RATE_LIMIT_SEARCH_QPS: Exceeding QPS limit``），一旦按额度判定就会
    误判成「Key 不可用」，只有一个 Key 时直接放弃整轮搜图（事故：2026-12-01）。
    """
    text = f"{status} {detail}".lower()
    if any(hint in text for hint in _RATE_LIMIT_HINTS):
        return "rate_limited"
    code = str(status).strip()
    if code in ("401", "403"):
        return "key_unusable"
    if code == "429":
        return "rate_limited"
    if any(hint in text for hint in _QUOTA_HINTS + _AUTH_FAIL_HINTS):
        return "key_unusable"
    return "other"


def _min_interval_s() -> float:
    """两次千帆请求之间的最小间隔（秒）。"""
    try:
        return max(0.0, float(os.environ.get("TRAVELGEN_QIANFAN_MIN_INTERVAL", "1.0")))
    except (TypeError, ValueError):
        return 1.0


def _throttle() -> None:
    """账号级节流：串行发送并保证两次请求至少间隔 _min_interval_s()。

    搜图时 4~8 个镜头是并发跑的（asyncio.to_thread），不节流会瞬间打出十几条
    请求直接撞 QPS 上限；这里用进程锁把并发收成排队，代价是总耗时变长但不会失败。
    """
    global _last_request_at
    interval = _min_interval_s()
    with _throttle_lock:
        wait = interval - (time.monotonic() - _last_request_at)
        if wait > 0:
            time.sleep(wait)
        _last_request_at = time.monotonic()


def _retry_delay(attempt: int, exc: urllib.error.HTTPError | None = None) -> float:
    """退避时长：优先用服务端 Retry-After，其次用固定序列。"""
    if exc is not None and exc.headers:
        retry_after = exc.headers.get("Retry-After")
        try:
            if retry_after:
                return max(0.5, min(float(retry_after), 10.0))
        except (TypeError, ValueError):
            pass
    return _RETRY_DELAYS[min(attempt, len(_RETRY_DELAYS) - 1)]


def _request_once(provider: dict, api_key: str, query: str, limit: int) -> list[dict]:
    """用指定 Key 搜索一次。

    429/QPS → 内部退避重试；仍失败抛 _RateLimited（上层提示稍后重试）。
    额度耗尽/认证失败 → 抛 _KeyUnusable（换下一个 Key）。
    其它 → 抛 RuntimeError。
    """
    body = {
        "messages": [{"content": query, "role": "user"}],
        "search_source": provider.get("search_source", "baidu_search_v2"),
        "resource_type_filter": [{"type": "image", "top_k": limit}],
    }
    url = provider["base_url"].rstrip("/") + provider.get("endpoint", "/web_search")

    last_detail = ""
    for attempt in range(len(_RETRY_DELAYS)):
        _throttle()  # 每条请求先排队，避免并发撞 QPS
        request = urllib.request.Request(
            url,
            data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=25) as response:
                payload = json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", "replace")[:500]
            kind = _classify_error(exc.code, detail)
            if kind == "key_unusable":
                raise _KeyUnusable(f"HTTP {exc.code}: {detail}") from exc
            if kind == "rate_limited":
                last_detail = f"HTTP {exc.code}: {detail}"
                if attempt < len(_RETRY_DELAYS) - 1:
                    time.sleep(_retry_delay(attempt, exc))
                    continue
                raise _RateLimited(last_detail) from exc
            raise RuntimeError(f"百度千帆图片搜索失败 HTTP {exc.code}: {detail}") from exc
        except OSError as exc:
            last_detail = f"连接百度千帆图片搜索失败: {getattr(exc, 'reason', exc)}"
            if attempt < len(_RETRY_DELAYS) - 1:
                time.sleep(_retry_delay(attempt))
                continue
            raise RuntimeError(last_detail) from exc

        if not isinstance(payload, dict):
            raise RuntimeError("百度千帆图片搜索返回格式异常")
        if payload.get("code") and payload.get("message"):
            message = f"{payload['code']}: {payload['message']}"
            kind = _classify_error(payload.get("code"), message)
            if kind == "key_unusable":
                raise _KeyUnusable(message)
            if kind == "rate_limited":
                last_detail = message
                if attempt < len(_RETRY_DELAYS) - 1:
                    time.sleep(_retry_delay(attempt))
                    continue
                raise _RateLimited(message)
            raise RuntimeError(f"百度千帆图片搜索错误 {message}")
        return _extract_images(payload, query=query)[:limit]

    raise _RateLimited(last_detail or "重试后仍失败")


def _search_by_query(provider: dict, query: str, limit: int) -> list[dict]:
    """按单个 query 搜索图片，返回带稳定 candidate_id 的候选。

    支持多 Key：某一 Key 额度耗尽/认证失败时自动切换到下一个。
    限流（QPS）不换 Key（按账号计，换 Key 无效），直接上抛让调用方稍后重试。
    错误信息里绝不包含 Key 本身。
    """
    global _key_index
    keys = _candidate_keys(provider)
    if not keys:
        raise RuntimeError("百度千帆图片搜索未配置 API Key")
    query = (query or "").strip()
    if not query:
        return []
    limit = max(1, min(30, int(limit or provider.get("top_k", 30))))

    start = _key_index % len(keys)
    last_error = None
    for offset in range(len(keys)):
        index = (start + offset) % len(keys)
        try:
            result = _request_once(provider, keys[index], query, limit)
        except _KeyUnusable as exc:
            last_error = exc
            continue
        except _RateLimited as exc:
            # 不切换 Key、不标记 Key 不可用：稍后重试即可
            raise RuntimeError(
                f"百度千帆图片搜索触发 QPS 限流，已自动重试仍失败，请稍后重试（{exc}）"
            ) from None
        _key_index = index
        return result
    raise RuntimeError(
        f"百度千帆图片搜索 Key 不可用（共 {len(keys)} 个，额度耗尽或认证失败）：{last_error}")


def search_images(provider: dict, city: str, location: str, theme: str = "", top_k: int | None = None) -> list[dict]:
    """地点级搜索（旧入口，兼容调用）。新流程请用 search_shot_images。"""
    city, location, theme = (city or "").strip(), (location or "").strip(), (theme or "").strip()
    query = _generate_search_keyword(city, location, theme)
    if not query:
        raise RuntimeError("城市和景点不能为空")
    return _search_by_query(provider, query, top_k or provider.get("top_k", 30))


def generate_shot_queries(city: str, location: str, shot: dict) -> list[str]:
    """镜头级搜索词：优先用 Director 预生成的 search_queries，缺了再兜底拼接。"""
    queries = [str(q).strip() for q in (shot.get("search_queries") or []) if str(q).strip()]
    if queries:
        return queries[:3]
    parts = [p for p in (
        city, location, shot.get("subject"), shot.get("shot_size"), shot.get("time_of_day"), "实景"
    ) if p]
    return [" ".join(parts)]


def search_shot_images(provider: dict, city: str, location: str, shot: dict, top_k: int | None = None) -> list[dict]:
    """按镜头需求搜图：遍历该镜头的 search_queries 分别搜索并去重，候选带 shot_index。

    单条 query 失败（限流/网络）不拖垮整个镜头：跳过它继续搜剩下的 query，
    只要还有 query 成功就返回部分结果；全部失败才抛出第一个错误。
    """
    queries = generate_shot_queries(city, location, shot)
    if not queries:
        return []
    target = max(1, int(top_k or 6))
    per_query = max(2, (target + len(queries) - 1) // len(queries))
    found, seen = [], set()
    errors: list[str] = []
    for query in queries:
        try:
            candidates = _search_by_query(provider, query, per_query)
        except RuntimeError as exc:
            errors.append(str(exc))
            continue
        for candidate in candidates:
            if candidate["image_url"] in seen:
                continue
            seen.add(candidate["image_url"])
            candidate["shot_index"] = shot.get("shot_index")
            candidate["shot_size"] = shot.get("shot_size")
            candidate["time_of_day"] = shot.get("time_of_day")
            candidate["subject"] = shot.get("subject")
            found.append(candidate)
    if not found and errors:
        raise RuntimeError(errors[0])
    return found[: target]


def regenerate_shot_queries(city: str, location: str, shot: dict) -> list[str]:
    """用户改过骨架后，用 LLM 根据镜头字段重新生成 search_queries（对齐派生字段）。"""
    kimi = model_client.load_config()
    if not kimi:
        return generate_shot_queries(city, location, shot)
    prompt = f"""根据镜头需求生成 2 个图片搜索关键词，每个不超过 20 字。
城市：{city or ''}｜地点：{location or ''}
画面主体：{shot.get('subject', '')}｜景别：{shot.get('shot_size', '')}｜时间：{shot.get('time_of_day', '')}
要求：关键词须含地点+主体+景别+时间，自然通顺，适合图片搜索。
只输出 JSON 数组，例如 ["西湖 全景 航拍 清晨 薄雾"]。"""
    text = model_client.call_model(kimi, [{"role": "user", "content": prompt}], temperature=0.7)
    if text:
        match = __import__("re").search(r"\[.*\]", text or "", __import__("re").S)
        if match:
            try:
                arr = json.loads(match.group(0))
                if isinstance(arr, list):
                    cleaned = [str(q).strip() for q in arr if str(q).strip()]
                    if cleaned:
                        return cleaned[:3]
            except (ValueError, TypeError):
                pass
    return generate_shot_queries(city, location, shot)


# 放宽搜索词时要丢掉的「缩小结果范围」的词：景别与具体时段。
_RELAX_NOISE_WORDS = (
    "大特写", "特写", "近景", "中景", "中近景", "全景", "远景", "微距", "航拍",
    "俯拍", "仰拍", "慢动作", "延时",
    "清晨", "早晨", "上午", "中午", "下午", "黄昏", "傍晚", "夜晚", "夜里", "深夜",
)

RELAXED_QUERY_PROMPT = """你是图片搜索关键词助手。某个镜头按原需求搜不到图片，现在要你把搜索词**放宽**，让它能搜到可用的实景图。

镜头原需求：
- 画面主体：{subject}
- 景别：{shot_size}
- 时间：{time_of_day}
- 地点：{city} {location}

放宽规则（按顺序执行）：
1. 删掉过细的动作与物件细节，只留「谁 / 在哪 / 做什么大类」。
   例如「市场商铺里封箱胶带与计算器按键的双手」→「市场商铺 双手 交易」。
2. 删掉景别（特写/近景/中景/全景）和时间（上午/清晨/黄昏）——这些词组会大幅缩小结果范围。
3. 最后一个词只保留「地点 + 场景大类」，保证一定能命中。

只输出 JSON 数组，2~3 个搜索词，从具体到宽泛排列，每个不超过 15 字。
例如：["市场商铺 双手 交易", "市场商铺 实景", "市场商铺"]"""


def _core_subject(subject: str) -> str:
    """从镜头主体里抽「中心词」，用于放宽搜索（LLM 不可用时的本地规则）。

    「市场商铺里封箱胶带与计算器按键的双手」→「双手」
    「特写：西湖断桥上的游客」→「西湖断桥上的游客」（去掉景别后再取）
    """
    text = str(subject or "").strip()
    for word in _RELAX_NOISE_WORDS:
        text = text.replace(word, "")
    text = text.strip("：: ，,、")
    # 取「的」后面的中心词：修饰语越具体越搜不到，中心词才是画面主体
    if "的" in text:
        text = text.rsplit("的", 1)[1]
    # 并列物件取最后一个（「封箱胶带与计算器按键」→「计算器按键」）
    for sep in ("与", "和", "及"):
        if sep in text:
            text = text.rsplit(sep, 1)[1]
    return text.strip("：: ，,、" )


def _rule_based_relaxed_queries(subject: str, city: str, location: str) -> list[str]:
    """LLM 不可用时的本地放宽规则：地点+中心词 → 地点 → 中心词。"""
    place = " ".join(part for part in (city, location) if part).strip()
    core = _core_subject(subject)
    queries: list[str] = []
    for text in (
        " ".join(part for part in (place, core) if part),
        place,
        core,
    ):
        text = text.strip()
        if text and text not in queries:
            queries.append(text)
    return queries[:3]


def generate_fallback_queries(city: str, location: str, shot: dict) -> list[str]:
    """首轮搜不到图时，把镜头需求**放宽**成更容易命中的搜索词。

    为什么要放宽：镜头主体经常写得极细（「市场商铺里封箱胶带与计算器按键的双手」
    +「特写」+「上午」），按这串词搜实景图几乎不可能命中；放宽成「市场商铺 双手 交易」
    才搜得到。

    返回 2~3 条从具体到宽泛的搜索词。LLM 未配置/调用失败时退回本地规则，
    保证任何时候都有一组可用的放宽词。
    """
    city = (city or "").strip()
    location = (location or "").strip()
    subject = str(shot.get("subject") or "").strip()
    shot_size = str(shot.get("shot_size") or "").strip()
    time_of_day = str(shot.get("time_of_day") or "").strip()

    fallback = _rule_based_relaxed_queries(subject, city, location)

    kimi = model_client.load_config()
    if not kimi:
        return fallback

    prompt = RELAXED_QUERY_PROMPT.format(
        subject=subject or "未说明", shot_size=shot_size or "未说明",
        time_of_day=time_of_day or "未说明", city=city or "未说明",
        location=location or "未说明")
    try:
        text = model_client.call_model(kimi, [{"role": "user", "content": prompt}], temperature=0.5)
    except Exception:
        return fallback
    if text:
        match = __import__("re").search(r"\[.*\]", text or "", __import__("re").S)
        if match:
            try:
                arr = json.loads(match.group(0))
            except (ValueError, TypeError):
                arr = None
            if isinstance(arr, list):
                cleaned = [str(q).strip() for q in arr if str(q).strip()]
                if cleaned:
                    # LLM 的放宽词在前，本地规则兜底在后（去重、最多 3 条）
                    for query in fallback:
                        if query not in cleaned:
                            cleaned.append(query)
                    return cleaned[:3]
    return fallback
