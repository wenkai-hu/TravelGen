# -*- coding: utf-8 -*-
"""豆包 VLM 客户端：逐张图片提取可追溯的视觉事实，不判断地点真伪。"""

import base64
import json
import mimetypes
import re
import time
import urllib.error
import urllib.request


VISUAL_OBSERVATION_PROMPT = """你是文旅视频项目的实景参考图分析器。只记录图片中直接可见的内容，同时给出这张图能否作为实景参考图的质量判定。

约束：
1. 不要根据文件名、用户暗示或常识断言具体地点；无法从画面确认的地名放入 uncertain。
2. 不要编造建筑年代、历史事件、精确地理位置或不可见区域。
3. 输出一个严格 JSON 对象，不要 Markdown 代码块或额外说明。

质量判定（quality）：
- verdict 为 "pass" 或 "reject"。
- 出现以下任一情况判 reject 并写 reject_reason：
  - watermark：画面有明显水印、logo、文字标；
  - low_quality：模糊、噪点严重、分辨率低、过度压缩；
  - collage：多张照片拼接/拼贴的合成图；
  - mismatch：画面主体与期望的旅游实景明显不符（如纯人物自拍、纯室内、纯商品图）。
- 通过时 verdict="pass"、reject_reason=null。

输出结构：
{
  "summary": "整体画面概述",
  "visible_elements": ["直接可见主体、建筑、道路、山水和植被"],
  "spatial_layout": ["画面中稳定的相对位置关系"],
  "architecture_and_materials": ["可见建筑形态、材质和色彩"],
  "viewpoint": {
    "camera_position": "地面/高位/无法判断",
    "angle": "平视/俯视/仰视/无法判断",
    "shot_size": "远景/全景/中景/近景/特写",
    "orientation_clues": ["只能基于画面描述的朝向线索"]
  },
  "lighting_weather_season": {
    "time_of_day": "可见判断或无法判断",
    "weather": "可见判断或无法判断",
    "season": "可见判断或无法判断"
  },
  "must_keep_candidates": ["该地点可辨识的稳定结构特征（建筑轮廓、材质色彩、地标部件、稳定方位）；不要写人物动作、机位、光线、构图或照片里的临时元素"],
  "allowed_changes": ["不破坏地点辨识度时可以自由设计的内容：运镜与景别、人物动作与走位、天气与光线变化、烟雾/水汽/落叶/飞鸟等环境细节、前景遮挡"],
  "suitable_shots": ["图片能够支持或合理延伸的镜头设计"],
  "unsupported_or_risky_shots": ["仅凭这张图无法可靠生成的视角或结构，如没拍到过的高空俯瞰、看不到的背面立面"],
  "visible_text": ["能明确读出的文字；没有则为空数组"],
  "uncertain": ["无法确认或可能误判的内容"],
  "quality": {
    "verdict": "pass",
    "reject_reason": null
  }
}"""


def _data_uri(path: str) -> str:
    mime = mimetypes.guess_type(path)[0] or "image/jpeg"
    with open(path, "rb") as f:
        encoded = base64.b64encode(f.read()).decode("ascii")
    return f"data:{mime};base64,{encoded}"


def _extract_json(text: str) -> dict:
    cleaned = (text or "").strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned, flags=re.I)
        cleaned = re.sub(r"\s*```$", "", cleaned)
    try:
        data = json.loads(cleaned)
    except json.JSONDecodeError:
        match = re.search(r"\{.*\}", cleaned, re.S)
        if not match:
            raise RuntimeError("VLM 没有返回 JSON 对象")
        try:
            data = json.loads(match.group(0))
        except json.JSONDecodeError as exc:
            raise RuntimeError(f"VLM JSON 解析失败: {exc}") from exc
    if not isinstance(data, dict):
        raise RuntimeError("VLM 返回值不是 JSON 对象")
    return data


def analyze_image(provider: dict, image_path: str, prompt: str | None = None) -> dict:
    """分析一张本地图片，返回 analysis + 模型与用量元数据。

    prompt 缺省用实景参考图观察提示词；图片素材库等其它场景可传入自定义提示词。
    """
    if not provider or not provider.get("api_key"):
        raise RuntimeError("VLM provider 未配置 API Key")
    body = {
        "model": provider["model"],
        "messages": [{
            "role": "user",
            "content": [
                {"type": "text", "text": prompt or VISUAL_OBSERVATION_PROMPT},
                {"type": "image_url", "image_url": {
                    "url": _data_uri(image_path),
                    "detail": provider.get("detail", "high"),
                }},
            ],
        }],
        "thinking": {"type": provider.get("thinking", "disabled")},
        "temperature": 0.1,
        "max_completion_tokens": int(provider.get("max_completion_tokens", 1600)),
    }
    request_data = json.dumps(body, ensure_ascii=False).encode("utf-8")
    url = provider["base_url"].rstrip("/") + "/chat/completions"
    started = time.perf_counter()
    last_error = None
    for attempt in range(3):
        request = urllib.request.Request(
            url,
            data=request_data,
            headers={
                "Authorization": f"Bearer {provider['api_key']}",
                "Content-Type": "application/json",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=180) as response:
                payload = json.loads(response.read().decode("utf-8"))
            choices = payload.get("choices") or []
            content = ((choices[0].get("message") or {}).get("content") if choices else "") or ""
            if not isinstance(content, str) or not content.strip():
                raise RuntimeError("VLM 返回正文为空；请确认 thinking=disabled 或提高输出上限")
            return {
                "model": provider["model"],
                "prompt_version": "visual_observation_v1",
                "elapsed_s": round(time.perf_counter() - started, 3),
                "usage": payload.get("usage", {}),
                "analysis": _extract_json(content),
            }
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", "replace")[:500]
            last_error = RuntimeError(f"VLM 调用失败 HTTP {exc.code}: {detail}")
            if exc.code != 429 or attempt == 2:
                raise last_error from exc
            time.sleep(2 * (attempt + 1))
        except OSError as exc:
            # URLError / RemoteDisconnected（ConnectionResetError）/ TimeoutError 等瞬态网络问题都重试。
            # RemoteDisconnected 在读响应体时对端断开，属于 ConnectionResetError 而不是 URLError，
            # 之前这里只捕 URLError 会把它漏掉直接向上抛——图库模式下项目往往只有 1 张候选图，
            # 一次瞬断就让整步「参考图分析」失败。
            reason = getattr(exc, "reason", None) or str(exc)
            last_error = RuntimeError(f"连接 VLM 失败: {reason}")
            if attempt == 2:
                raise last_error from exc
            time.sleep(2 * (attempt + 1))
    raise last_error or RuntimeError("VLM 调用失败")
