# -*- coding: utf-8 -*-
"""分镜 JSON 硬校验（Storyboard Schema v1，docs/Storyboard_Schema_v1.md）+ 枚举归一化。

策略（三层防线）：
1. 校验：枚举逐项检查 + 镜头数按参考图和总时长推导 + 每镜 4-120s + 总时长严格等于目标
2. 归一化：LLM 常见枚举漂移（如 "暮色"→"黄昏"、"侧俯"→"侧拍"、"地面"→"地面机位"）自动修正后落库
3. 无法归一化的字段仍判失败 → 上游带错误重试
"""
import json, re

TIME_ENUM = ["清晨", "上午", "午后", "黄昏", "入夜"]
CAMERA_TYPE_ENUM = ["航拍", "无人机", "固定机位", "地面机位", "移动机位"]
MOVEMENT_ENUM = ["固定", "推", "拉", "摇", "移", "跟", "升降", "环绕"]
ANGLE_ENUM = ["俯拍", "平拍", "仰拍", "侧拍"]
SHOT_SIZE_ENUM = ["大远景", "全景", "中景", "近景", "特写"]

# 新项目的 Shot 是完整视觉镜头；超过 15 秒时底层续写同一镜头。
SHOT_MIN, SHOT_MAX = 4, 120
SEGMENT_MIN, SEGMENT_MAX = 4, 15


def max_useful_references(target_s):
    """时长决定的参考图有效上限：再多也消化不掉。

    生成阶段镜头数会一并参考这个上限；前端拿它给用户提示还能再选几张 ——
    必须从这里取，别在前端复制公式，否则时长规则一改就不同步。
    """
    return min(target_s // SHOT_MIN, max(1, round(target_s / 7)))


def shot_count_range(target_s, reference_count=None):
    """有实景图时，镜头数按参考图数量与时长推导，不给模型制造无图镜头。

    这是**生成阶段**的镜头数策略（一张图对应一个镜头）；生成后在镜头编辑里
    同一张参考图可以被多个 Shot 复用，不受这里约束。
    """
    if reference_count is not None:
        count = min(reference_count, max_useful_references(target_s))
        return count, count
    min_shots = max(1, -(-target_s // 15))
    return min_shots, max(min_shots, target_s // 4)

# 常见变体 → 标准枚举（LLM 漂移实测：暮色/侧俯/地面/推进 等）
TIME_ALIASES = {"暮色": "黄昏", "夕照": "黄昏", "傍晚": "黄昏", "夜晚": "入夜", "深夜": "入夜",
                "黎明": "清晨", "拂晓": "清晨", "日出": "清晨", "白天": "上午", "正午": "午后",
                "中午": "午后", "午后时光": "午后", "清晨日出": "清晨"}
CAMERA_ALIASES = {"地面": "地面机位", "固定": "固定机位", "移动": "移动机位", "航拍机": "航拍",
                  "无人机航拍": "无人机", "空中": "航拍"}
ANGLE_ALIASES = {"侧俯": "侧拍", "俯侧": "俯拍", "仰视": "仰拍", "鸟瞰": "俯拍", "平视": "平拍"}
SHOT_ALIASES = {"远景": "大远景", "大全景": "大远景", "全身": "全景", "半身": "中景", "面部": "特写"}
MOVEMENT_ALIASES = {"推进": "推", "拉近": "拉", "推近": "推", "平移": "移", "跟随": "跟",
                    "环绕飞行": "环绕", "上升": "升降", "下降": "升降", "摇移": "摇", "跟拍": "跟"}


def _normalize(value, enum, aliases):
    """枚举归一化：精确 → 别名 → 子串包含 → 组合词首字位置。返回 (归一化值, 是否成功)。"""
    if not isinstance(value, str):
        return value, False
    v = value.strip()
    if v in enum:
        return v, True
    if v in aliases and aliases[v] in enum:
        return aliases[v], True
    for e in enum:  # 子串包含（如 "地面" → "地面机位"、"推进" → "推"）
        if e in v or v in e:
            return e, True
    # 组合词：取位置最靠前的枚举首字（如 "侧俯" → "侧拍"）
    best = None
    for e in enum:
        idx = v.find(e[0])
        if idx != -1 and (best is None or idx < best[0]):
            best = (idx, e)
    if best:
        return best[1], True
    return v, False


def extract_json(text):
    """抽取首个 {...} 块解析；返回 (data, error)。"""
    m = re.search(r"\{.*\}", text, re.S)
    if not m:
        return None, "未找到 JSON 对象"
    try:
        return json.loads(m.group(0)), ""
    except json.JSONDecodeError as e:
        return None, f"JSON 解析失败: {e}"


def normalize_shot(sh):
    """单 shot 枚举归一化 + 必填字段校验（全量校验与 PUT shot 共用）。返回 (ok, errors, shot)，原地归一化。"""
    sid = sh.get("shot_id")
    errors = []
    if not isinstance(sid, int):
        errors.append("shot 非整数编号")
    if not isinstance(sh.get("duration_s"), int) or not (SHOT_MIN <= sh["duration_s"] <= SHOT_MAX):
        errors.append(f"shot {sid}: duration_s 需为 {SHOT_MIN}-{SHOT_MAX} 的整数")
    cam = sh.setdefault("camera", {})
    cam["type"], ok1 = _normalize(cam.get("type"), CAMERA_TYPE_ENUM, CAMERA_ALIASES)
    cam["movement"], ok2 = _normalize(cam.get("movement"), MOVEMENT_ENUM, MOVEMENT_ALIASES)
    cam["angle"], ok3 = _normalize(cam.get("angle"), ANGLE_ENUM, ANGLE_ALIASES)
    if not ok1:
        errors.append(f"shot {sid}: camera.type 无法归一化: {cam.get('type')}")
    if not ok2:
        errors.append(f"shot {sid}: camera.movement 无法归一化: {cam.get('movement')}")
    if not ok3:
        errors.append(f"shot {sid}: camera.angle 无法归一化: {cam.get('angle')}")
    sh["shot_size"], ok4 = _normalize(sh.get("shot_size"), SHOT_SIZE_ENUM, SHOT_ALIASES)
    if not ok4:
        errors.append(f"shot {sid}: shot_size 无法归一化: {sh.get('shot_size')}")
    for field in ("subject", "background", "prompt"):
        if not isinstance(sh.get(field), str) or not sh[field].strip():
            errors.append(f"shot {sid}: {field} 为空")
    narration = sh.get("narration", "")
    if narration is not None and not isinstance(narration, str):
        errors.append(f"shot {sid}: narration 需为字符串")
    sh["narration"] = str(narration or "").strip()
    return not errors, errors, sh


def validate_shot_patch(patch):
    """PUT shot 部分字段校验：只检查出现的字段，camera 嵌套归一化。返回 (ok, errors, patch)。"""
    errors = []
    if "duration_s" in patch:
        d = patch["duration_s"]
        if not isinstance(d, int) or not (SHOT_MIN <= d <= SHOT_MAX):
            errors.append(f"duration_s 需为 {SHOT_MIN}-{SHOT_MAX} 的整数")
    cam = patch.get("camera")
    if cam is not None:
        if not isinstance(cam, dict):
            errors.append("camera 需为对象")
        else:
            if "type" in cam:
                cam["type"], ok = _normalize(cam["type"], CAMERA_TYPE_ENUM, CAMERA_ALIASES)
                if not ok:
                    errors.append(f"camera.type 无法归一化: {cam['type']}")
            if "movement" in cam:
                cam["movement"], ok = _normalize(cam["movement"], MOVEMENT_ENUM, MOVEMENT_ALIASES)
                if not ok:
                    errors.append(f"camera.movement 无法归一化: {cam['movement']}")
            if "angle" in cam:
                cam["angle"], ok = _normalize(cam["angle"], ANGLE_ENUM, ANGLE_ALIASES)
                if not ok:
                    errors.append(f"camera.angle 无法归一化: {cam['angle']}")
    if "shot_size" in patch:
        patch["shot_size"], ok = _normalize(patch["shot_size"], SHOT_SIZE_ENUM, SHOT_ALIASES)
        if not ok:
            errors.append(f"shot_size 无法归一化: {patch['shot_size']}")
    for field in ("subject", "background", "prompt"):
        if field in patch and (not isinstance(patch[field], str) or not patch[field].strip()):
            errors.append(f"{field} 不能为空")
    if "narration" in patch and not isinstance(patch["narration"], str):
        errors.append("narration 需为字符串")
    return not errors, errors, patch


def validate_and_normalize(text, target_s=60, reference_count=None):
    """完整校验 + 归一化；返回 (ok, errors, data)。ok 时 data 为归一化后的分镜数据。

    target_s 为成片目标时长（用户输入 duration_s）。Segment 时长直接来自 Shot 合计，
    因而必须严格等于目标，不能通过补静帧掩盖规划误差。
    """
    data, err = extract_json(text)
    if data is None:
        return False, [err], None
    errors = []

    if not isinstance(data, dict) or not isinstance(data.get("theme"), str) or not data["theme"]:
        errors.append("缺少 theme")
    scenes = data.get("scenes")
    if not isinstance(scenes, list) or not scenes:
        return False, errors + ["缺少 scenes 数组"], None

    shots = []
    for sc in scenes:
        sid = sc.get("scene_id")
        if not isinstance(sid, int):
            errors.append(f"scene 非整数编号: {sid}")
        sc["time"], ok_t = _normalize(sc.get("time"), TIME_ENUM, TIME_ALIASES)
        if not ok_t:
            errors.append(f"scene {sid}: time 无法归一化: {sc.get('time')}")
        for sh in sc.get("shot_list", []):
            shots.append(sh)

    # shot_id 须全片唯一（LLM 常按 scene 重新从 1 编号 → 撞车，导致生成过滤/文件命名/结果合并串卡）。
    # 重复或非法则按场景顺序重排为 1..N，与枚举归一化同哲学：自动纠正落库，不浪费 LLM 重试。
    ids = [sh.get("shot_id") for sh in shots]
    if any(not isinstance(i, int) or i < 1 for i in ids) or \
            len(set(i for i in ids if isinstance(i, int))) != len(ids):
        for new_id, sh in enumerate(shots, 1):
            sh["shot_id"] = new_id

    for sh in shots:
        ok, errs, _ = normalize_shot(sh)
        errors.extend(errs)

    min_shots, max_shots = shot_count_range(target_s, reference_count)
    if not min_shots <= len(shots) <= max_shots:
        errors.append(f"镜头总数 {len(shots)} 需在 {min_shots}-{max_shots}（时长{target_s}s ÷ 每镜{SHOT_MIN}-{SHOT_MAX}s）")
    total = sum(sh.get("duration_s", 0) for sh in shots if isinstance(sh.get("duration_s"), int))
    if total != target_s:
        errors.append(f"所有 Shot 总时长必须严格等于 {target_s}s，实际 {total}s")

    return not errors, errors, data


def validate(text):
    """兼容旧接口：只校验不归一化。"""
    ok, errors, _ = validate_and_normalize(text)
    return ok, errors


# ── 旁白文案的 JSON 噪声清洗 ──
# 模型偶尔直接返回 JSON（[{"time": "【0-7s】", "text": "…"}, …] + alternative_titles/hashtags），
# 旧的纯正则解析会把 JSON 片段当段落正文塞进文案卡，用户看到的就是
# 【0-7s】 ", "text": "西湖的秋，先醒在苏堤。…" }, { "time": …
_COPYWRITING_META_KEYS = ('"alternative_titles"', '"hashtags"', '"titles"')
_TS_MARKER = re.compile(r"【\s*\d+\s*-\s*\d+\s*s\s*】")


def clean_copywriting_text(text: str) -> str:
    """剥掉误进正文的 JSON 残留，并把内嵌的【a-bs】时间戳断成多行。

    两类用途：
    1. 解析新输出时兜底（JSON 解析失败但正文里混进了 JSON 片段）；
    2. 历史脏数据自愈 —— ``Project.copywriting_text`` 读取时也过一遍，
       已经写坏的段落不需要迁移就能重新变成可读文案。
    时间戳断行后，确认文案时 ``_parse_cw`` 才能按段落重新切开。
    """
    s = (text or "").strip()
    if not s:
        return ""
    if any(token in s for token in ('"text"', '"time"', '"alternative_titles"', '"hashtags"')):
        # 标题 / 标签属于元数据，不属于旁白正文：从第一个元数据键处截断
        for key in _COPYWRITING_META_KEYS:
            cut = s.find(key)
            if cut > 0:
                s = s[:cut]
        # 去掉 JSON 结构与键名残留（只在确认是 JSON 残留时才动手，避免误伤正常引号）
        s = re.sub(r'"?\s*,?\s*"(?:time|text|duration_s)"\s*:\s*"?', " ", s)
        s = re.sub(r'"?\s*[\]}]\s*,?\s*[\[{]?\s*"?', " ", s)
        s = re.sub(r'^\s*[\[{]\s*"?', " ", s)
        s = s.replace('"', " ")
    # 时间戳前断行：让“一段里塞了四段旁白”的脏数据恢复成四行
    if len(_TS_MARKER.findall(s)) > 1:
        s = re.sub(r"[ \t]*(?=【\s*\d+\s*-\s*\d+\s*s\s*】)", "\n", s)
    s = re.sub(r"[ \t]+", " ", s)
    s = re.sub(r"\n{2,}", "\n", s)
    return s.strip().strip("，,;；\"'{}[] ")


def clean_hashtag(tag: str) -> str:
    """标签同样是脏数据重灾区（``#西湖秋色",`` 这种尾部残留）。"""
    return re.sub(r"[\s\"'，,;；\]}]+$", "", str(tag or "").strip()).strip()


def clean_titles(titles) -> list[str]:
    """标题列表清洗：剥 JSON 残留与书名号，保序去空。"""
    out: list[str] = []
    for title in titles if isinstance(titles, list) else []:
        name = clean_copywriting_text(str(title)).strip().strip("《》\"'“”「」 ")
        if name and name not in out:
            out.append(name)
    return out[:2]


def clean_hashtags(tags) -> list[str]:
    """标签列表清洗：只保留以 # 开头的，去掉 JSON 尾巴。"""
    out: list[str] = []
    for tag in tags if isinstance(tags, list) else []:
        cleaned = clean_hashtag(str(tag))
        if cleaned.startswith("#") and cleaned not in out:
            out.append(cleaned)
    return out[:3]
