# -*- coding: utf-8 -*-
"""OpenAI 兼容模型调用 + 配置加载（从 experiments/run_llm_benchmark.py 迁移，去实验专用逻辑）。

读 experiments/config.json（含各家 API Key，gitignore 不入库）；
文件不存在或环境变量 TRAVELGEN_MOCK=1 时返回 None，上层走 demo 模式（回放 Phase 3 成果）。
"""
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


def load_seedance_config():
    """返回火山方舟 Seedance provider（视频生成）；不可用返回 None。"""
    return load_provider("seedance")


def load_vlm_config():
    """返回景点参考图视觉理解 provider；不可用返回 None。"""
    return load_provider("vlm")


def load_image_search_config():
    """返回百度千帆图片搜索 provider；不可用返回 None。"""
    return load_provider("qianfan_image_search")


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
