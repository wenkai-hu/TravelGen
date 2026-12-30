# -*- coding: utf-8 -*-
"""OpenAI 兼容模型调用 + 配置加载（从 experiments/run_llm_benchmark.py 迁移，去实验专用逻辑）。

读 experiments/config.json（含各家 API Key，gitignore 不入库）；
文件不存在或环境变量 TRAVELGEN_MOCK=1 时返回 None，上层走 demo 模式（回放 Phase 3 成果）。
"""
import asyncio
import json, os, time, urllib.request, urllib.error

from . import http_transport

from ..core.config import CONFIG_PATH, REPO


def _read_env_value(relative_path, key):
    """从仓库内 .env 读取单个值；只用于本地开发配置，不修改进程环境。"""
    if not relative_path or not key:
        return ""
    path = relative_path if os.path.isabs(relative_path) else os.path.join(REPO, relative_path)
    if not os.path.exists(path):
        return ""
    with open(path, encoding="utf-8-sig") as f:
        for raw in f:
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            name, value = line.split("=", 1)
            if name.strip() == key:
                return value.strip().strip('"').strip("'")
    return ""


def _resolve_provider(config, provider, seen=None):
    """解析 credential_provider / api_key_env，返回不会修改原配置的 provider 副本。"""
    resolved = dict(provider)
    seen = set(seen or ())
    name = resolved.get("name", "")
    if name in seen:
        raise ValueError(f"provider 凭证引用成环: {name}")
    seen.add(name)

    source_name = resolved.get("credential_provider")
    if source_name and not resolved.get("api_key"):
        source = next((p for p in config.get("providers", []) if p.get("name") == source_name), None)
        if source:
            resolved["api_key"] = _resolve_provider(config, source, seen).get("api_key", "")

    env_name = resolved.get("api_key_env")
    if env_name and not resolved.get("api_key"):
        resolved["api_key"] = os.environ.get(env_name, "") or _read_env_value(
            resolved.get("env_file"), env_name)

    # 多 Key 轮换：主 Key 额度用尽时自动切到备用 Key（如免费额度 50 次/账号）。
    # api_key_env_fallbacks 放环境变量名（推荐，Key 不落配置文件）；
    # api_key_fallbacks 可直接放明文，仅用于本地调试。
    keys: list[str] = []
    primary = str(resolved.get("api_key") or "").strip()
    if primary:
        keys.append(primary)
    for extra_env in resolved.get("api_key_env_fallbacks") or []:
        extra = (os.environ.get(str(extra_env), "") or _read_env_value(
            resolved.get("env_file"), str(extra_env))).strip()
        if extra and extra not in keys:
            keys.append(extra)
    for extra in resolved.get("api_key_fallbacks") or []:
        extra = str(extra or "").strip()
        if extra and extra not in keys:
            keys.append(extra)
    resolved["api_keys"] = keys
    return resolved


def load_provider(name):
    """从统一配置取 provider，并解析共享凭证与环境变量；不可用返回 None。"""
    if os.environ.get("TRAVELGEN_MOCK") == "1":
        return None
    if not os.path.exists(CONFIG_PATH):
        return None
    with open(CONFIG_PATH, encoding="utf-8") as f:
        cfg = json.load(f)
    for p in cfg.get("providers", []):
        if p.get("name") == name:
            return _resolve_provider(cfg, p)
    return None


def load_config():
    """返回 kimi provider 配置（管线文案/分镜首选模型）；不可用返回 None。"""
    return load_provider("kimi")


def load_agent_config():
    """返回编排 agent 的 provider（Ark deepseek-v4-pro 等）；未配置回退 kimi。"""
    return load_provider("agent") or load_config()


def load_seedance_config():
    """返回火山方舟 Seedance 2.0 provider（视频生成）；不可用返回 None。

    TRAVELGEN_DISABLE_VIDEO=1 强制走模拟视频生成（占位视频），用于本地联调与测试，
    避免调用真实 Seedance 产生费用。
    """
    if os.environ.get("TRAVELGEN_DISABLE_VIDEO") == "1":
        return None
    return load_provider("seedance")


def load_seedance_25_config():
    """返回 Seedance 2.5 provider（视频生成）；不可用返回 None。

    2.5 走的是**方舟 Agent Plan 订阅**，Key 与 Base URL 都和通用 API 不同：
      - Base URL: https://ark.cn-beijing.volces.com/api/plan/v3
      - Key:      订阅后在 Agent Plan「密钥管理」里复制的那把（api_key_env 注入）
    拿通用 /api/v3 的 Key 去访问这里是 401（反之亦然），两套 Key 不能混用。
    """
    if os.environ.get("TRAVELGEN_DISABLE_VIDEO") == "1":
        return None
    return load_provider("seedance_25")


def load_h3_config():
    """返回自建 MiniMax H3 provider（视频生成，经 frp 回环到校内 5090）；不可用返回 None。

    TRAVELGEN_DISABLE_VIDEO=1 强制走模拟视频生成，与 Seedance 同一开关。
    """
    if os.environ.get("TRAVELGEN_DISABLE_VIDEO") == "1":
        return None
    return load_provider("h3")


def load_video_config(video_model: str | None):
    """按前端的视频模型档位返回 provider：seedance-2.5 / seedance-2.0 / h3。

    档位含义（与 constants.VIDEO_MODELS 对应）：
      seedance-2.5 → 方舟 Agent Plan 的 doubao-seedance-2-5（支持 1080p）
      seedance-2.0 → 通用 API 的 doubao-seedance-2-0-fast（最高 720p）
      h3           → 自建 MiniMax H3

    2.5 未配置（没注入 Agent Plan Key）时自动退回 2.0，保证生成不中断。
    """
    model = (video_model or "").strip()
    if model == "h3":
        return load_h3_config()
    if model == "seedance-2.0":
        return load_seedance_config()
    # seedance-2.5 或未知/缺省：优先 2.5，没配好就退回 2.0
    return load_seedance_25_config() or load_seedance_config()


def load_vlm_config():
    """返回景点参考图视觉理解 provider；不可用返回 None。"""
    return load_provider("vlm")


def load_image_search_config():
    """返回百度千帆图片搜索 provider；不可用返回 None。

    注意：千帆额度只留给「按镜头搜实景图」；Agent 的联网搜索走方舟，不占用这份额度。
    """
    return load_provider("qianfan_image_search")


def load_doubao_search_config():
    """返回豆包搜索（Search Infinity）provider；不可用返回 None。

    只做文字信息搜索（文搜文，SearchType=web），供 Agent 的 web_search 工具与
    工作台 grounding 使用。图片搜索仍走千帆（qianfan_image_search），豆包不参与搜图。
    """
    return load_provider("doubao_search")


def load_embedding_config():
    """返回图片语义向量化 provider（doubao-embedding-vision）；不可用返回 None。"""
    return load_provider("embedding")


class ModelCallError(RuntimeError):
    """可安全展示的模型调用错误，不包含密钥或原始请求/响应。"""


def call_model(provider, messages, temperature=None, *, raise_on_error=False):
    """返回回复文本；最多尝试 4 次。默认失败返回 None，可显式要求抛出安全错误。"""
    temp = temperature if temperature is not None else float(provider.get("temperature", 0.7))
    url = provider["base_url"].rstrip("/") + "/chat/completions"
    headers = {"Content-Type": "application/json", "Authorization": f"Bearer {provider['api_key']}"}
    body = json.dumps({"model": provider["model"], "messages": messages,
                       "temperature": temp}).encode("utf-8")
    req = urllib.request.Request(url, data=body, headers=headers)
    for attempt in range(4):
        try:
            data = http_transport.request_json(req, timeout=300)
            content = data["choices"][0]["message"]["content"]
            if not isinstance(content, str) or not content.strip():
                raise ValueError("empty model content")
            return content.strip()
        except urllib.error.HTTPError as e:
            if e.code == 429 and attempt < 3:
                time.sleep(20 * (attempt + 1))
                continue
            if raise_on_error:
                raise ModelCallError(f"模型接口调用失败（HTTP {e.code}）") from None
            return None
        except Exception as exc:
            if attempt < 3:
                time.sleep(10)
                continue
            if raise_on_error:
                if isinstance(exc, (ValueError, KeyError, IndexError, TypeError)):
                    message = "模型接口未返回有效回复内容"
                else:
                    message = "模型接口连接失败或超时，请检查网络与服务状态"
                raise ModelCallError(message) from None
            return None


def call_model_full(provider, messages, tools=None, temperature=None, *, raise_on_error=False):
    """带工具调用（function calling）的完整返回。

    返回 choices[0].message 字典，包含 content / tool_calls / reasoning_content（若模型提供）。
    失败返回 None；raise_on_error=True 时抛 ModelCallError。
    """
    temp = temperature if temperature is not None else float(provider.get("temperature", 0.7))
    url = provider["base_url"].rstrip("/") + "/chat/completions"
    headers = {"Content-Type": "application/json", "Authorization": f"Bearer {provider['api_key']}"}
    payload = {"model": provider["model"], "messages": messages, "temperature": temp}
    if tools:
        payload["tools"] = tools
    body = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(url, data=body, headers=headers)
    for attempt in range(4):
        try:
            data = http_transport.request_json(req, timeout=300)
            return data["choices"][0]["message"]
        except urllib.error.HTTPError as e:
            if e.code == 429 and attempt < 3:
                time.sleep(20 * (attempt + 1))
                continue
            if raise_on_error:
                raise ModelCallError(f"模型接口调用失败（HTTP {e.code}）") from None
            return None
        except Exception as exc:
            if attempt < 3:
                time.sleep(10)
                continue
            if raise_on_error:
                raise ModelCallError("模型接口连接失败或超时，请检查网络与服务状态") from None
            return None
    return None


def _sse_pump(req, queue):
    """在工作线程里读 SSE 流，把每个 delta 丢进队列；结束放 None，异常放 ("__error__", exc)。"""
    try:
        with urllib.request.urlopen(req, timeout=300) as resp:
            for raw in resp:
                line = raw.decode("utf-8", "replace").strip()
                if not line or not line.startswith("data:"):
                    continue
                payload = line[len("data:"):].strip()
                if payload == "[DONE]":
                    break
                try:
                    obj = json.loads(payload)
                except json.JSONDecodeError:
                    continue
                choices = obj.get("choices") or []
                if choices:
                    queue.put_nowait(choices[0].get("delta") or {})
    except Exception as exc:  # noqa: BLE001
        queue.put_nowait(("__error__", exc))
    finally:
        queue.put_nowait(None)


def _stream_request(provider, messages, tools, temperature):
    temp = temperature if temperature is not None else float(provider.get("temperature", 0.7))
    url = provider["base_url"].rstrip("/") + "/chat/completions"
    payload = {"model": provider["model"], "messages": messages,
               "temperature": temp, "stream": True}
    if tools:
        payload["tools"] = tools
        payload["tool_choice"] = "auto"
    return urllib.request.Request(
        url, data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json",
                 "Authorization": f"Bearer {provider['api_key']}"})


async def call_model_stream(provider, messages, temperature=None):
    """纯文本流式调用：异步生成器，逐块产出 (kind, text)。

    kind ∈ {"content", "reasoning"}：content 是正文增量，reasoning 是模型思考增量
    （DeepSeek/部分 Kimi 模型的 reasoning_content 字段，缺失时跳过）。
    """
    req = _stream_request(provider, messages, None, temperature)
    queue: asyncio.Queue = asyncio.Queue()
    task = asyncio.create_task(asyncio.to_thread(_sse_pump, req, queue))
    try:
        while True:
            item = await queue.get()
            if item is None:
                break
            if isinstance(item, tuple) and item and item[0] == "__error__":
                raise item[1]
            if item.get("content"):
                yield "content", item["content"]
            if item.get("reasoning_content"):
                yield "reasoning", item["reasoning_content"]
    finally:
        await task


async def stream_chat(provider, messages, tools=None, temperature=None):
    """带工具调用的流式对话：边收边产出增量，最后产出累积好的完整 message。

    产出元组：
      ("reasoning", text)  模型思考增量
      ("content",   text)  正文增量
      ("final", message)   流结束后的完整 assistant message（含累积的 tool_calls）

    tool_calls 的增量按 index 累积：先出现 id/name，后续 chunks 只带 arguments 片段。
    """
    req = _stream_request(provider, messages, tools, temperature)
    queue: asyncio.Queue = asyncio.Queue()
    task = asyncio.create_task(asyncio.to_thread(_sse_pump, req, queue))

    content_parts: list[str] = []
    reasoning_parts: list[str] = []
    calls: dict[int, dict] = {}
    try:
        while True:
            item = await queue.get()
            if item is None:
                break
            if isinstance(item, tuple) and item and item[0] == "__error__":
                raise item[1]
            reasoning = item.get("reasoning_content")
            if reasoning:
                reasoning_parts.append(reasoning)
                yield "reasoning", reasoning
            text = item.get("content")
            if text:
                content_parts.append(text)
                yield "content", text
            for call in item.get("tool_calls") or []:
                index = int(call.get("index") or 0)
                slot = calls.setdefault(index, {"id": "", "type": "function",
                                                "function": {"name": "", "arguments": ""}})
                if call.get("id"):
                    slot["id"] = call["id"]
                fn = call.get("function") or {}
                if fn.get("name"):
                    slot["function"]["name"] = fn["name"]
                if fn.get("arguments"):
                    slot["function"]["arguments"] += fn["arguments"]
    finally:
        await task

    message = {"role": "assistant",
               "content": "".join(content_parts) or None,
               "reasoning_content": "".join(reasoning_parts) or None}
    if calls:
        message["tool_calls"] = [calls[i] for i in sorted(calls)]
    yield "final", message
