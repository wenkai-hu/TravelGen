# -*- coding: utf-8 -*-
"""图片素材库的 RAG 落地：内容寻址落盘 + VLM 自动打标，支撑语义检索。

三档来源（手动上传 / 合作方一键导入 / 千帆选图自动归档）最终都落到这里：
- store_image 把图片字节按 SHA256 内容寻址写进 assets/library/images/，重复图只存一份；
- tag_image 调用 VLM 把图片理解成「概述 + 描述 + 语义标签」，标签写回 ImageRecord，
  检索时按标签/描述命中，这就是「图片 RAG」的索引与召回环节。
"""
from __future__ import annotations

import hashlib
import json
import os
import re

from ..core.config import REPO
from . import embedding, model_client, visual_rag, vlm_client

LIBRARY_IMAGE_ROOT = os.path.join(REPO, "assets", "library", "images")
UPLOAD_URL_PREFIX = "/assets/library/images/"

# ── RAG 召回参数（全部由真实图库实测校准）──
# 打分 = RAG_VISUAL_WEIGHT × 画面向量余弦 + (1-RAG_VISUAL_WEIGHT) × 文本向量余弦
# 画面向量用多模态模型直接编码图片，反映「实际画了什么」；文本向量反映「被怎么描述」。
# 实测（69 张浙江图库，w=0.65）：
#   库中不存在的画面（荷叶水珠 0.332 / 火锅 0.258 / 地铁 0.206）都低于任何一档阈值；
#   真实匹配（雁荡山瀑布 0.471 / 云和梯田 0.538 / 水纹图 0.613 / 西湖湖面 0.476 /
#            乌镇夜景 0.42~0.49）高于阈值。
# 分两档：地点已被结构化元数据确认的图，允许稍低的相关性（0.38）；
#        地点无法确认的图，要求更强的画面匹配（0.45）。
RAG_VISUAL_WEIGHT = 0.65
RAG_MIN_SIMILARITY_PLACED = 0.38
RAG_MIN_SIMILARITY = 0.45
# 图片缺向量时走关键词兜底的命中词数门槛（仅 embedding 服务不可用时使用）
RAG_MIN_KEYWORD_HITS = 2

# 入库打标提示词：既生成可检索的语义元数据，也尝试识别「现实中的哪个景点」。
# 地点识别已实测：知名景点（西湖/乌镇/江郎山/云和梯田）能准确识别，
# 陌生或通用风景会老实留空（置信度 low），不会编造 —— 所以可以作为自动元数据来源，
# 用户不需要在上传时手动标注，事后发现不对再改即可。
IMAGE_TAGGING_PROMPT = """你是文旅图片素材库的自动标引助手。请只依据画面内容，为这张图生成可检索的元数据，并尝试识别拍摄地。

一、地点识别（重要）
- 只有当你从画面里可辨识的地标特征**确信**这是现实中的哪个具体景点时，才填写 spot；
- 只是「像某类风景」不算确信，必须能指出具体依据（如标志性建筑、地貌、结构）；
- 认不出就把 spot / city 留空字符串，**不要猜测、不要编造**；
- 判断依据只能来自画面，不要因为文件名或常识联想就下结论。

二、标签
标签要具体、可检索，覆盖：主体/景物、场景类型（如 山水/古镇/海岸/城市天际线/夜景）、
时间与天气、景别与视角、风格氛围。

输出一个严格 JSON 对象，不要 Markdown 代码块或额外说明：
{
  "summary": "一句话画面概述",
  "description": "两三句话的检索描述，含主体、环境、氛围",
  "tags": ["6-12 个中文标签，从具体到抽象"],
  "scene": "场景大类，如 自然风光/城市人文/节庆活动/美食/人物/其他",
  "spot": "能确信识别时的具体景点名，如 杭州西湖；认不出则为空字符串",
  "city": "该景点所在城市，如 杭州；认不出则为空字符串",
  "spot_confidence": "high/medium/low",
  "spot_reason": "识别依据；认不出则为空字符串"
}"""


def _validated_bytes(data: bytes):
    """复用参考图校验：限体积、限格式，返回 (extension, width, height)。"""
    return visual_rag._validated_image(data)


def store_image(data: bytes) -> dict:
    """校验并内容寻址落盘，返回 {storage_key, url, sha256, width, height}。"""
    extension, width, height = _validated_bytes(data)
    sha = hashlib.sha256(data).hexdigest()
    filename = f"{sha[:24]}{extension}"
    os.makedirs(LIBRARY_IMAGE_ROOT, exist_ok=True)
    path = os.path.join(LIBRARY_IMAGE_ROOT, filename)
    if not os.path.isfile(path):
        with open(path, "wb") as f:
            f.write(data)
    return {
        "storage_key": f"library/images/{filename}",
        "url": f"{UPLOAD_URL_PREFIX}{filename}",
        "sha256": sha,
        "width": width,
        "height": height,
    }


def tags_from_analysis(analysis: dict) -> list[str]:
    """从 VLM 分析结果提取稳定的语义标签（做去重、限长）。"""
    if not isinstance(analysis, dict):
        return []
    raw: list[str] = []
    for key in ("tags", "scene", "city_hint", "summary"):
        value = analysis.get(key)
        if isinstance(value, str) and value.strip():
            raw.append(value.strip())
    seen, result = set(), []
    for token in raw:
        if token and token not in seen:
            seen.add(token)
            result.append(token)
    return result[:20]


def tags_from_reference_analysis(analysis: dict) -> list[str]:
    """从实景参考图观察结果（VISUAL_OBSERVATION_PROMPT 结构）提取检索标签。

    千帆选图归档时复用参考图已经跑过的 VLM 分析，避免重复打标。
    """
    if not isinstance(analysis, dict):
        return []
    raw: list[str] = []
    summary = str(analysis.get("summary", "")).strip()
    if summary:
        raw.append(summary)
    for key in ("visible_elements", "must_keep_candidates", "suitable_shots"):
        for item in analysis.get(key) or []:
            if isinstance(item, str) and item.strip():
                raw.append(item.strip())
    viewpoint = analysis.get("viewpoint")
    if isinstance(viewpoint, dict):
        for key in ("shot_size", "angle"):
            value = str(viewpoint.get(key) or "").strip()
            if value and value != "无法判断":
                raw.append(value)
    lighting = analysis.get("lighting_weather_season")
    if isinstance(lighting, dict):
        for key in ("time_of_day", "weather", "season"):
            value = str(lighting.get(key) or "").strip()
            if value and value != "无法判断":
                raw.append(value)
    seen, result = set(), []
    for token in raw:
        token = token[:30].strip()
        if token and token not in seen:
            seen.add(token)
            result.append(token)
    return result[:20]


def tag_image(provider: dict, image_path: str) -> dict:
    """VLM 分析一张本地图片，返回语义元数据 + 尝试识别的景点。

    返回 {summary, description, tags, spot, city, spot_confidence, spot_reason, analysis_status}。
    provider 不可用时返回空标签、状态 unavailable，不阻断入库。
    spot/city 认不出时为空字符串 —— 上层只在非空时才写进 metadata，不覆盖已有值。
    """
    if not provider or not provider.get("api_key"):
        return {"summary": "", "description": "", "tags": [], "spot": "", "city": "",
                "spot_confidence": "", "spot_reason": "",
                "analysis_status": "unavailable"}
    observation = vlm_client.analyze_image(provider, image_path, prompt=IMAGE_TAGGING_PROMPT)
    analysis = observation.get("analysis") or {}
    tags = [str(t).strip() for t in (analysis.get("tags") or []) if str(t).strip()]
    if analysis.get("scene") and str(analysis["scene"]).strip() not in tags:
        tags.insert(0, str(analysis["scene"]).strip())
    spot = str(analysis.get("spot") or "").strip()
    city = str(analysis.get("city") or "").strip()
    # 置信度 low 时不采信地点，避免把模型的弱判断写成权威元数据
    confidence = str(analysis.get("spot_confidence") or "").strip().lower()
    if confidence == "low":
        spot = ""
    return {
        "summary": str(analysis.get("summary", "")).strip(),
        "description": str(analysis.get("description", "")).strip(),
        "tags": tags[:20],
        "spot": spot,
        "city": city if spot else "",
        "spot_confidence": confidence,
        "spot_reason": str(analysis.get("spot_reason") or "").strip(),
        "analysis_status": "completed",
    }


def index_text(image: dict) -> str:
    """图片的语义索引文本：把 VLM 标签/描述/地点拼接成 embedding 的输入。"""
    metadata = image.get("metadata") or {}
    return " ".join(str(value) for value in (
        image.get("name", ""), image.get("description", ""),
        " ".join(image.get("tags") or []),
        metadata.get("place_name", ""), metadata.get("city", ""),
        metadata.get("source_name", ""),
    )).strip()


def embed_image(image: dict, image_path: str | None = None) -> list[float] | None:
    """给一张图片算文本向量（名称/描述/标签）。"""
    text = index_text(image)
    if not text:
        return None
    try:
        return embedding.embed_texts([text])[0]
    except Exception:
        return None


def embed_visual(image_path: str) -> list[float] | None:
    """给一张图片算画面向量（多模态直接编码图片内容）。失败返回 None。"""
    try:
        return embedding.embed_image(image_path)
    except Exception:
        return None


def library_path_from_url(url: str) -> str | None:
    """/assets/library/images/{filename} → 本地绝对路径；越界/不存在返回 None。

    选图页把素材库图片当参考候选时，确认阶段（cache_candidate）用这个函数读回本地文件，
    不再走网络下载。
    """
    if not url or not url.startswith(UPLOAD_URL_PREFIX):
        return None
    name = url[len(UPLOAD_URL_PREFIX):]
    if not name or "/" in name or "\\" in name or ".." in name:
        return None
    path = os.path.join(LIBRARY_IMAGE_ROOT, name)
    return path if os.path.isfile(path) else None


def _image_text(image: dict) -> str:
    """素材库图片的可检索文本：名称/描述/标签/地点/来源拼接。"""
    return index_text(image).lower()


def _shot_query(shot: dict) -> str:
    """镜头的「画面内容」查询：只取主体/景别/时间，不含项目城市与景点。

    把项目地点拼进每个镜头的查询会让「火锅」「地铁」这类镜头也带上地点信号，
    从而把该景点的图片全捞回来——地点应该用来过滤候选，而不是用来制造语义相似度。
    """
    parts = [shot.get("subject"), shot.get("shot_size"), shot.get("time_of_day")]
    return " ".join(str(p).strip() for p in parts if p and str(p).strip())


def _place_matches(location: str, place: str) -> bool:
    """项目地点与图片地点是否指向同一景点（互包含即可，如 西湖 / 杭州西湖）。"""
    if not location or not place:
        return False
    return location in place or place in location


# 查询规范化提示词：让 LLM 把镜头需求写成「对齐向量库文本索引」的自然语言查询。
RAG_QUERY_PROMPT = """你是文旅图片检索的查询优化助手。根据镜头需求，为每个镜头生成一句「描述画面内容」的自然语言查询。

背景：图片素材库的文本索引形如
"杭州西湖。西湖北岸湖面与湖心岛，远处可见城市天际线。 标签：湖泊、湖心岛、游船、城市天际线。"
你的查询会被 embedding 成向量，与该索引做余弦相似度匹配。

重要约束：
1. **只描述画面内容**：主体、景物、景别、时间/天气、氛围、可检索的场景词；
2. **不要写城市名或景点名**（地点由系统另行按元数据过滤，写进查询会让所有镜头都被同一地点主导）；
3. 只描述画面，不要写拍摄建议，不要出现"根据""需要""请"等指令词。

只输出 JSON 数组，顺序与输入一致，例如：
["湖面全景，白天，湖心岛与远处城市天际线。 标签：湖泊、岛屿、全景、白天、城市天际线"]

输入：
镜头需求：{shots_json}
"""


def _parse_query_array(text: str) -> list | None:
    """从 LLM 回复里抠出 JSON 数组；解析失败返回 None。"""
    if not text:
        return None
    match = re.search(r"\[.*\]", text, re.S)
    if not match:
        return None
    try:
        arr = json.loads(match.group(0))
    except (ValueError, TypeError):
        return None
    return arr if isinstance(arr, list) else None


def normalize_rag_queries(city: str, location: str, shots: list[dict]) -> list[str]:
    """把镜头需求用 LLM 规范成「对齐向量库格式」的自然语言查询，供 embedding 检索。

    直接拼关键词（"杭州 西湖 全景 白天"）与索引文本（自然语言 + "标签："）分布不一致，
    相似度会打折；这里先让 LLM 整理成同风格的一句话。
    LLM 未配置 / 调用失败 / 返回不可用时，降级回关键词拼接（_shot_query），保证离线可用。
    """
    fallback = [_shot_query(s) for s in shots]
    if not shots:
        return fallback
    provider = model_client.load_config()
    if not provider:
        return fallback
    shot_brief = [
        {"subject": str(s.get("subject") or ""), "shot_size": str(s.get("shot_size") or ""),
         "time_of_day": str(s.get("time_of_day") or "")}
        for s in shots
    ]
    prompt = RAG_QUERY_PROMPT.format(shots_json=json.dumps(shot_brief, ensure_ascii=False))
    try:
        text = model_client.call_model(
            provider, [{"role": "user", "content": prompt}], temperature=0.3)
        arr = _parse_query_array(text)
        if arr:
            result = []
            for i in range(len(shots)):
                q = str(arr[i]).strip() if i < len(arr) else ""
                result.append(q or fallback[i])
            return result
    except Exception:
        pass
    return fallback


def _keyword_score(query: str, image: dict) -> int:
    """关键词兜底打分：查询与图片文本/地点的命中次数（语义路不可用时）。"""
    text = _image_text(image)
    metadata = image.get("metadata") or {}
    place = (metadata.get("place_name") or "").lower()
    img_city = (metadata.get("city") or "").lower()
    keywords = [kw for kw in query.split() if kw]
    score = sum(1 for kw in keywords if kw in text)
    if query in text:
        score += 3
    if place and query.split() and place in query:
        score += 4
    if img_city and img_city in query:
        score += 2
    return score


def fused_similarity(query_vec: list[float], image: dict) -> float | None:
    """图片与查询的相关性：画面向量为主 + 文本向量为辅。

    - 画面向量（visual_vector）由多模态模型直接编码图片，是本检索的主力；
    - 文本向量（vector）由名称/描述/标签编码，补充地点与文字信息；
    - 缺任一路时用另一路，两路都没有返回 None（该图不可检索）。
    """
    visual = image.get("visual_vector") or []
    text = image.get("vector") or []
    sv = embedding.cosine(query_vec, visual) if visual else None
    st = embedding.cosine(query_vec, text) if text else None
    if sv is not None and st is not None:
        return RAG_VISUAL_WEIGHT * sv + (1 - RAG_VISUAL_WEIGHT) * st
    if sv is not None:
        return sv
    if st is not None:
        return st
    return None


def _keyword_as_similarity(kw_score: int, threshold: float) -> float:
    """关键词分(0~10) → 与余弦相似度可比的 0~1 尺度。

    只作为「图片还没有向量时」的补位：稳定落在阈值上方一点点（最多 +0.02），
    确保它能被注入、但绝不会压过真正的语义匹配。
    """
    return threshold + min(0.02, 0.001 * max(kw_score, RAG_MIN_KEYWORD_HITS))


def recommend_images(images: list[dict], city: str, location: str,
                     shots: list[dict], per_shot: int = 3,
                     exclude_urls: set | None = None) -> list[dict]:
    """RAG 召回：按镜头画面内容做多模态向量检索，宁缺毋滥。

    每个候选图的分数 = 0.65×画面向量余弦 + 0.35×文本向量余弦（见 fused_similarity），
    再叠加两项硬条件：
      1. 地点过滤：图片标注地点与项目地点不是同一景点 → 排除（避免同城不同景点混入）；
      2. 相关性阈值：融合分 < RAG_MIN_SIMILARITY → 排除。
    没有图达标就不注入 —— 不保证每个镜头都有 RAG 推荐，也绝不为了凑数放宽。
    每张图最多给一个镜头使用；单镜头最多 per_shot 张。
    """
    exclude_urls = exclude_urls or set()
    location = (location or "").strip().lower()

    # 素材库为空时直接返回：再往下会给每个镜头算一次 query 向量（真实网络请求），
    # 库里一张图都没有时这些 embedding 完全是白花时间和额度。
    if not any(img.get("available") for img in images):
        return []

    queries = [q.lower() for q in normalize_rag_queries(city, location, shots)]
    semantic = False
    query_vectors: list[list[float] | None] = [None] * len(queries)
    try:
        if any(q for q in queries):
            query_vectors = embedding.embed_texts([q or " " for q in queries])
            semantic = True
    except Exception:
        semantic = False

    recommended: list[dict] = []
    used: set = set()
    for idx, shot in enumerate(shots):
        query = queries[idx]
        if not query:
            continue
        scored: list[tuple[float, dict]] = []
        for img in images:
            if img.get("id") in used or not img.get("available"):
                continue
            if img.get("url") in exclude_urls:
                continue
            # 地点过滤：明确属于别的景点，不参与本镜头
            place = str((img.get("metadata") or {}).get("place_name") or "").strip().lower()
            if place and location and not _place_matches(location, place):
                continue
            matched_place = bool(place and location and _place_matches(location, place))
            threshold = (RAG_MIN_SIMILARITY_PLACED if matched_place
                         else RAG_MIN_SIMILARITY)
            if semantic:
                score = fused_similarity(query_vectors[idx], img)
                if score is None:
                    # 两路向量都缺失：退回关键词兜底，门槛更严
                    kw = _keyword_score(query, img)
                    if kw < RAG_MIN_KEYWORD_HITS * 2:
                        continue
                    score = _keyword_as_similarity(kw, threshold)
                if score < threshold:
                    continue
                scored.append((score, img))
            else:
                kw = _keyword_score(query, img)
                if kw < RAG_MIN_KEYWORD_HITS:
                    continue
                scored.append((_keyword_as_similarity(kw, threshold), img))
        scored.sort(key=lambda item: -item[0])
        for _score, img in scored[:per_shot]:
            used.add(img["id"])
            recommended.append({
                "candidate_id": "rag_" + img["id"],
                "query": query,
                "image_url": img["url"],
                "title": img["name"],
                "source_page_url": "",
                "provider": "rag_library",
                "shot_index": shot.get("shot_index"),
                "shot_size": shot.get("shot_size"),
                "time_of_day": shot.get("time_of_day"),
                "subject": shot.get("subject"),
            })
    return recommended
