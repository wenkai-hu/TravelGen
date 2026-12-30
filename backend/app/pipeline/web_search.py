# -*- coding: utf-8 -*-
"""豆包搜索（Search Infinity / 联网搜索 API）接入：文字信息搜索（文搜文）。

为什么需要它：本地文旅知识库只覆盖十几个地标（关键词子串匹配），用户提到的小众景点
（如西湖「绿水芙蓉亭」）必然查不到。此前 agent 只有 kb_search，工作台只有本地知识库，
两条链路都缺联网检索。

职责边界（按需求约定）：
- 文字信息搜索（SearchType=web）→ 本文件，Agent 的 web_search 工具 + 工作台 grounding。
- 图片搜索（SearchType=image）→ 仍走千帆（reference_search.py），豆包不参与搜图。

API Key 接入方式（官方文档）：
- URL:     https://open.feedcoopapi.com/search_api/web_search
- Method:  POST
- Header:  Authorization: Bearer <API_KEY>
- 请求体:  {"Query", "SearchType": "web", "Count", "Filter", ...}
- 响应体:  {"ResponseMetadata": {..., "Error": {Code, Message} | 空}, "Result": {...}}

免费额度：每月 500 次/账号（与 Global 版共用）。
整体关闭：TRAVELGEN_DISABLE_WEB_SEARCH=1。
"""
from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request

from . import model_client
from ..core.config import ASSET_ROOT

DEFAULT_TOP_K = 5
TIMEOUT_S = 20

# 豆包搜索业务错误码 → 一句人话（官方文档「错误处理」章节）。
_DOUBAO_ERRORS = {
    "10400": "搜索请求参数错误",
    "10401": "无效的搜索 API Key",
    "10402": "非法的搜索类型（可能未开通该类型）",
    "10403": "账号未开通搜索服务",
    "10406": "免费搜索额度已用尽（可在控制台开通付费）",
    "10409": "订阅套餐不支持当前搜索类型",
    "10410": "无可用订阅套餐",
    "10412": "订阅套餐剩余额度不足",
    "10500": "搜索服务内部错误",
    "700429": "搜索并发超限（QPS 限流），请稍后再试",
}

# 认证 / 额度类 HTTP 状态或关键词：不再重试。
_AUTH_HINTS = ("quota", "limit", "exceed", "insufficient", "balance", "arrear",
               "forbidden", "unauthorized", "invalid", "authentication",
               "额度", "配额", "欠费", "余额", "超出")

# 额度耗尽类业务错误码：命中后应「暂停」联网搜索，而不是继续按量付费。
# 10406 免费额度已用尽 / 10410 无可用订阅套餐 / 10412 订阅套餐剩余额度不足。
_QUOTA_EXHAUSTED_CODES = ("10406", "10410", "10412")

# 暂停标记：放在 assets/ 下（travelgen 可写；nginx `~ /\.` 已拒点文件，不外泄）。
_PAUSE_MARKER = os.path.join(ASSET_ROOT, ".doubao_search_paused.json")


class _QuotaExhausted(RuntimeError):
    """免费/套餐额度已用尽，应暂停联网搜索，避免进入按量付费。"""


def web_disabled() -> bool:
    return os.environ.get("TRAVELGEN_DISABLE_WEB_SEARCH") == "1"


def _same_month(ts: float) -> bool:
    now = time.localtime()
    t = time.localtime(ts)
    return now.tm_year == t.tm_year and now.tm_mon == t.tm_mon


def _pause_marker_read() -> dict | None:
    try:
        with open(_PAUSE_MARKER, encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def _pause_marker_write(reason: str) -> None:
    try:
        os.makedirs(os.path.dirname(_PAUSE_MARKER), exist_ok=True)
        with open(_PAUSE_MARKER, "w", encoding="utf-8") as f:
            json.dump({"paused_at": time.time(), "reason": reason}, f)
    except OSError:
        pass


def _pause_marker_clear() -> None:
    try:
        os.remove(_PAUSE_MARKER)
    except OSError:
        pass


def search_paused() -> bool:
    """是否因额度耗尽而暂停。跨自然月自动恢复（免费额度按月重置）。
    手动恢复：删除 marker 文件，或设 TRAVELGEN_DOUBAO_SEARCH_RESUME=1。"""
    if os.environ.get("TRAVELGEN_DOUBAO_SEARCH_RESUME") == "1":
        _pause_marker_clear()
        return False
    marker = _pause_marker_read()
    if not marker:
        return False
    paused_at = float(marker.get("paused_at") or 0)
    if paused_at and not _same_month(paused_at):
        _pause_marker_clear()  # 新月份：免费额度已重置
        return False
    return True


# 进程内结果缓存：同一条查询在多个项目/多轮对话里反复出现很常见（如「西湖」）。
# 豆包搜索按次计费，缓存能省掉重复调用与延迟。
_CACHE_TTL_S = 600
_CACHE_MAX = 200
_cache: dict[str, tuple[float, dict]] = {}


def _cache_get(key: str) -> dict | None:
    entry = _cache.get(key)
    if not entry:
        return None
    stored_at, payload = entry
    if time.time() - stored_at > _CACHE_TTL_S:
        _cache.pop(key, None)
        return None
    return payload


def _cache_put(key: str, payload: dict) -> None:
    if len(_cache) >= _CACHE_MAX:
        oldest = sorted(_cache.items(), key=lambda item: item[1][0])[: _CACHE_MAX // 2]
        for stale_key, _ in oldest:
            _cache.pop(stale_key, None)
    _cache[key] = (time.time(), payload)


def _friendly_error(status: int | None, code: str, message: str) -> str:
    if code and code in _DOUBAO_ERRORS:
        return _DOUBAO_ERRORS[code]
    if code:
        return f"豆包搜索错误 {code}：{message or '未知错误'}"
    if status is not None:
        text = f"{status} {message}".lower()
        if str(status) in ("401", "403") or any(h in text for h in _AUTH_HINTS):
            return "豆包搜索不可用（API Key 无效或额度已用尽）"
        if str(status) == "429":
            return "豆包搜索被限流，请稍后再试"
        return f"豆包搜索请求失败（HTTP {status}）"
    return message or "豆包搜索不可用"


def _request(query: str, count: int, filter_: dict | None = None) -> dict:
    """发一次文搜文，返回 Result 字典；业务错误/网络错误统一抛 RuntimeError。"""
    provider = model_client.load_doubao_search_config()
    if not provider or not provider.get("api_key"):
        raise RuntimeError("未配置豆包搜索（doubao_search）的 API Key")
    url = provider["base_url"].rstrip("/")
    body: dict = {"Query": query[:100], "SearchType": "web", "Count": count}
    if filter_:
        body["Filter"] = filter_

    request = urllib.request.Request(
        url,
        data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
        headers={"Authorization": f"Bearer {provider['api_key']}",
                 "Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT_S) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")[:300]
        raise RuntimeError(_friendly_error(exc.code, "", detail)) from exc
    except OSError as exc:
        raise RuntimeError(f"连接豆包搜索失败：{getattr(exc, 'reason', exc)}") from exc

    metadata = payload.get("ResponseMetadata") if isinstance(payload, dict) else {}
    error = metadata.get("Error") if isinstance(metadata, dict) else None
    if error and isinstance(error, dict):
        code = str(error.get("Code") or error.get("CodeN") or "").strip()
        message = str(error.get("Message") or "").strip()
        friendly = _friendly_error(None, code, message)
        if code in _QUOTA_EXHAUSTED_CODES:
            raise _QuotaExhausted(friendly)
        raise RuntimeError(friendly)
    result = payload.get("Result")
    if not isinstance(result, dict):
        raise RuntimeError("豆包搜索返回格式异常")
    return result


def _web_results(result: dict) -> list[dict]:
    """把 Result.WebResults 转成统一的 {title, url, snippet, source, date, ...} 结构。"""
    out, seen = [], set()
    for item in result.get("WebResults") or []:
        if not isinstance(item, dict):
            continue
        url = str(item.get("Url") or "").strip()
        title = str(item.get("Title") or "").strip()
        # 给大模型用的正文：优先 Summary（500~1000 字、和 query 相关），其次 Content，再退 Snippet。
        snippet = (str(item.get("Summary") or "").strip()
                   or str(item.get("Content") or "").strip()
                   or str(item.get("Snippet") or "").strip())
        if not (title or snippet):
            continue
        if url and url in seen:
            continue
        if url:
            seen.add(url)
        out.append({
            "title": title or url or "网页结果",
            "url": url,
            "snippet": snippet.replace("\n", " ")[:600],
            "source": str(item.get("SiteName") or "").strip(),
            "date": str(item.get("PublishTime") or "").strip(),
            "auth": str(item.get("AuthInfoDes") or "").strip(),
        })
    return out


def search(query: str, top_k: int = DEFAULT_TOP_K) -> dict:
    """文字信息搜索（文搜文）。返回 {query, results, provider, available, error}。

    results 非空即成功；error 非空表示「这次没能联网」，由调用方如实转述给用户。
    """
    query = (query or "").strip()
    if not query:
        return {"query": "", "results": [], "provider": "", "available": False,
                "error": "查询为空"}
    if web_disabled():
        return {"query": query, "results": [], "provider": "", "available": False,
                "error": "联网搜索已被配置关闭（TRAVELGEN_DISABLE_WEB_SEARCH=1）"}
    if search_paused():
        return {"query": query, "results": [], "provider": "doubao_search",
                "available": False,
                "error": "本月联网搜索免费额度已用尽，已自动暂停（下月自动恢复）"}

    top_k = max(1, min(50, int(top_k)))
    cache_key = f"web\u0000{top_k}\u0000{query}"
    cached = _cache_get(cache_key)
    if cached is not None:
        return cached

    try:
        result = _request(query, top_k, filter_={"NeedUrl": True})
    except _QuotaExhausted as exc:
        _pause_marker_write(str(exc))
        return {"query": query, "results": [], "provider": "doubao_search",
                "available": False,
                "error": f"{exc}；已自动暂停联网搜索，避免按量付费（下月自动恢复）"}
    except Exception as exc:  # noqa: BLE001
        return {"query": query, "results": [], "provider": "doubao_search",
                "available": False, "error": str(exc)}
    results = _web_results(result)[:top_k]
    payload = {"query": query, "results": results, "provider": "doubao_search",
               "available": bool(results), "error": "" if results else "未检索到相关结果"}
    _cache_put(cache_key, payload)
    return payload
