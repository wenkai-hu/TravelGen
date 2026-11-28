# -*- coding: utf-8 -*-
"""文本向量化客户端：把素材库图片的语义文本与查询文本 embed 成向量，支撑语义召回。

复用 experiments/config.json 里 name=embedding 的 provider（火山方舟
doubao-embedding-vision，多模态，走 /embeddings/multimodal，一次请求一个样本）。
调用约定与 test/RAG_Test/rag.py 保持一致：embedding 不可用时抛 RuntimeError，
上层据此降级关键词召回，保证离线也能自检逻辑。
"""
from __future__ import annotations

import json
import math
import urllib.error
import urllib.request

from . import model_client


def _provider() -> dict:
    provider = model_client.load_embedding_config()
    if not provider or not provider.get("api_key"):
        raise RuntimeError("embedding provider 未配置")
    return provider


def embed_texts(texts: list[str]) -> list[list[float]]:
    """把多段文本逐个向量化。

    多模态 vision 模型一次请求只接受一个样本（多条会熔成一个），所以逐条发；
    普通文本 embedding 模型走 OpenAI 兼容的 /embeddings。
    """
    if not texts:
        return []
    provider = _provider()
    model = str(provider.get("model", ""))
    base = provider["base_url"].rstrip("/")
    vision = "vision" in model.lower()
    headers = {"Content-Type": "application/json",
               "Authorization": f"Bearer {provider['api_key']}"}

    def _one(text: str) -> list[float]:
        if vision:
            endpoint = base + "/embeddings/multimodal"
            payload = {"model": model, "input": [{"type": "text", "text": text}]}
        else:
            endpoint = base + "/embeddings"
            payload = {"model": model, "input": [text]}
        req = urllib.request.Request(
            endpoint,
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers=headers,
        )
        try:
            with urllib.request.urlopen(req, timeout=60) as resp:
                data = json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            raise RuntimeError(
                f"embedding http {exc.code}: {exc.read().decode('utf-8', 'ignore')[:300]}"
            ) from exc
        item = data.get("data")
        if isinstance(item, list):
            item = item[0] if item else None
        vec = item.get("embedding") if isinstance(item, dict) else None
        if not vec:
            raise RuntimeError(f"embedding 响应不完整: {str(data)[:200]}")
        return [float(x) for x in vec]

    return [_one(text) for text in texts]


def cosine(a: list[float], b: list[float]) -> float:
    """余弦相似度：两个向量方向越一致值越接近 1。"""
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    if na == 0 or nb == 0:
        return 0.0
    return dot / (na * nb)


def embed_image(image_path: str) -> list[float] | None:
    """把「图片本身」编码成向量（多模态），与文本查询落在同一向量空间。

    这是图片 RAG 的正确做法：直接看画面内容，而不是把元数据文本向量化。
    实测图片向量对画面内容（瀑布/水纹/古镇夜景）的区分度明显优于元数据文本。
    非多模态模型或失败时返回 None，上层退回文本向量。
    """
    provider = _provider()
    model = str(provider.get("model", ""))
    if "vision" not in model.lower():
        return None
    import base64
    import mimetypes
    mime = mimetypes.guess_type(image_path)[0] or "image/png"
    with open(image_path, "rb") as f:
        uri = f"data:{mime};base64," + base64.b64encode(f.read()).decode()
    payload = {"model": model,
               "input": [{"type": "image_url", "image_url": {"url": uri}}]}
    req = urllib.request.Request(
        provider["base_url"].rstrip("/") + "/embeddings/multimodal",
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json",
                 "Authorization": f"Bearer {provider['api_key']}"},
    )
    try:
        with urllib.request.urlopen(req, timeout=120) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raise RuntimeError(
            f"图片向量化失败 http {exc.code}: {exc.read().decode('utf-8','ignore')[:200]}"
        ) from exc
    item = data.get("data")
    if isinstance(item, list):
        item = item[0] if item else None
    vec = item.get("embedding") if isinstance(item, dict) else None
    if not vec:
        raise RuntimeError(f"图片向量化响应不完整: {str(data)[:200]}")
    return [float(x) for x in vec]
