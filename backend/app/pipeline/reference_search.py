# -*- coding: utf-8 -*-
"""百度千帆景点图片搜索：按镜头需求分别搜图，用户选图前只产生候选，不直接信任为真实地点。

注：图片搜索固定走千帆；豆包搜索（Search Infinity）只做文字信息搜索（见 web_search.py），
不参与搜图。
"""
import hashlib
import json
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

# 「这个 Key 不能用了，换下一个」的信号：额度耗尽 / 认证失败类错误。
_KEY_UNUSABLE_HINTS = (
    "quota", "limit", "exceed", "insufficient", "balance", "arrear",
    "forbidden", "unauthorized", "invalid api key", "authentication",
    "额度", "配额", "欠费", "余额", "超出",
)


class _KeyUnusable(RuntimeError):
    """当前 Key 不可用（额度耗尽 / 认证失败），应切换到下一个 Key。"""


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


def _is_key_unusable(status, detail: str) -> bool:
    """额度/认证类错误判定：是则换 Key，否则按普通失败上抛。"""
    if str(status).strip() in ("401", "403", "429"):
        return True
    text = f"{status} {detail}".lower()
    return any(hint in text for hint in _KEY_UNUSABLE_HINTS)


def _request_once(provider: dict, api_key: str, query: str, limit: int) -> list[dict]:
    """用指定 Key 发一次搜索。额度/认证失败抛 _KeyUnusable，其它失败抛 RuntimeError。"""
    body = {
        "messages": [{"content": query, "role": "user"}],
        "search_source": provider.get("search_source", "baidu_search_v2"),
        "resource_type_filter": [{"type": "image", "top_k": limit}],
    }
    url = provider["base_url"].rstrip("/") + provider.get("endpoint", "/web_search")
    request = urllib.request.Request(
        url,
        data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    # 单次搜索 25s 超时、最多 2 次尝试：8 个镜头×2 条 query 时，最坏情况也能在 1 分钟内
    # 判定失败，而不是以前 40s×3 次尝试（单条 query 就能拖到 2 分钟）把整轮检索卡死。
    for attempt in range(2):
        try:
            with urllib.request.urlopen(request, timeout=25) as response:
                payload = json.loads(response.read().decode("utf-8"))
            break
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", "replace")[:500]
            if _is_key_unusable(exc.code, detail):
                raise _KeyUnusable(f"HTTP {exc.code}: {detail}") from exc
            raise RuntimeError(f"百度千帆图片搜索失败 HTTP {exc.code}: {detail}") from exc
        except OSError as exc:
            if attempt < 1:
                time.sleep(1.5)
                continue
            raise RuntimeError(f"连接百度千帆图片搜索失败: {getattr(exc, 'reason', exc)}") from exc

    if not isinstance(payload, dict):
        raise RuntimeError("百度千帆图片搜索返回格式异常")
    if payload.get("code") and payload.get("message"):
        message = f"{payload['code']}: {payload['message']}"
        if _is_key_unusable(payload.get("code"), message):
            raise _KeyUnusable(message)
        raise RuntimeError(f"百度千帆图片搜索错误 {message}")
    return _extract_images(payload, query=query)[:limit]


def _search_by_query(provider: dict, query: str, limit: int) -> list[dict]:
    """按单个 query 搜索图片，返回带稳定 candidate_id 的候选。

    支持多 Key：主 Key 额度用尽（免费额度 50 次/账号）时自动切换到备用 Key。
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
        _key_index = index
        return result
    raise RuntimeError(
        f"百度千帆图片搜索所有 Key 均不可用（共 {len(keys)} 个）：{last_error}")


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
    """按镜头需求搜图：遍历该镜头的 search_queries 分别搜索并去重，候选带 shot_index。"""
    queries = generate_shot_queries(city, location, shot)
    if not queries:
        return []
    target = max(1, int(top_k or 6))
    per_query = max(2, (target + len(queries) - 1) // len(queries))
    found, seen = [], set()
    for query in queries:
        for candidate in _search_by_query(provider, query, per_query):
            if candidate["image_url"] in seen:
                continue
            seen.add(candidate["image_url"])
            candidate["shot_index"] = shot.get("shot_index")
            candidate["shot_size"] = shot.get("shot_size")
            candidate["time_of_day"] = shot.get("time_of_day")
            candidate["subject"] = shot.get("subject")
            found.append(candidate)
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
