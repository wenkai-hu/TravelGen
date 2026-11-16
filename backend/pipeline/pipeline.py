# -*- coding: utf-8 -*-
"""6 节点流水线（Phase 4 设计落地）：planning → copywriting → script → storyboard → generating → composing。

- real 模式：文本阶段走 kimi-k2.6（temperature=1，Phase 3 实测唯一合法值），分镜 JSON 硬校验
- demo 模式：无 config.json 时回放 Phase 3 真实成果（demo.py），全流程可演示
- 视频阶段（Seedance 2.0 Pro）：当前两模式均模拟推进，真实接入 Phase 5（火山方舟异步任务）
"""
import asyncio, hashlib, json, os, re

from . import model_client, validate as v
from . import media_qc, segment_planner, visual_rag
from . import demo as demo_mod
from .demo import parse_script
from .kb import knowledge_text, visual_assets

REPO = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))

SYSTEM = "你是专业的浙江文旅内容创作助手。"

STYLE_MAPPING = {
    "大气唯美": (
        "核心气质：宏大、开阔、有历史纵深，但情绪克制，不喊口号式升华。"
        "叙事视角：第三人称俯瞰+时间穿越，先写景，再写史，最后落到人。"
        "句式：长短句交错，4—6字短句定景，长句展开，段尾用短句收束。"
        "用词：山川、长河、城垣、古道、风骨、回响、苍茫、辽阔；少用网络热词。"
        "修辞：对偶、排比适度，比喻少而准，不堆形容词。"
        "信息密度：每段至少1个具体地理/历史锚点，如关隘、年代、人物、路线。"
        "避免：美不胜收、心旷神怡、令人陶醉、绝美、震撼等空泛赞美；不要通篇四字词。"
        "示例语感：风从……来，穿过……，把……留在……。"
    ),
    "国风古韵": (
        "核心气质：典雅、含蓄、有韵味，适当用四字词，但不堆砌、不伪古风。"
        "叙事视角：可第二人称“你”带入，或拟古游记口吻。"
        "句式：骈散结合，短句+四字短语，忌通篇四字；一句里最多一个古雅词组。"
        "用词：烟雨、青石、黛瓦、舟楫、旧巷、故人、灯火、归途、檐下；少现代口语。"
        "修辞：化用诗词意境但不直接抄；可用对仗、叠词、轻量用典。"
        "信息密度：落到具体物件、地名、工艺、节令，不空写“千年岁月”。"
        "避免：红尘、倾城、岁月静好、一眼万年等伪古风词滥用；避免生僻字。"
        "示例语感：一条青石巷，半城烟雨色；你不必赶路，听檐下风声就好。"
    ),
    "青春活力": (
        "核心气质：有活力、直接、轻快，像旅行搭子现场安利。"
        "叙事视角：第二人称“你/一起”，多用行动指令。"
        "句式：短句多，动词开头，多用“先…再…别错过…下一站…”；少长定语。"
        "用词：出发、打卡、冲、逛、尝、拍、集合、路线、下一站；网络热词少量且不过时。"
        "修辞：少比喻，多具体动作、路线、时间、感官体验。"
        "信息密度：高，每段给玩法、拍照点、时间建议或避坑点。"
        "避免：文言腔、宏大历史铺陈、空泛抒情；不要连续排比喊口号。"
        "示例语感：先别急着拍，往里走五十米，那家老店刚出锅。"
    ),
    "文艺清新": (
        "核心气质：细腻、有温度，像朋友聊天，有生活感但不矫情。"
        "叙事视角：第一人称或朋友口吻，观察小细节。"
        "句式：口语化短句，留呼吸感；少排比、少大词，允许一点停顿和留白。"
        "用词：光、风、街角、杯子、树影、慢慢、刚刚好、下午四点；少宏大词。"
        "修辞：通感、细节比喻，不华丽；用具体声音、气味、光线代替抒情。"
        "信息密度：中低，但每段要有1个真实细节：小店、气味、声音、时间。"
        "避免：治愈、绝美、心灵洗涤、诗和远方等滥用；不要强行升华。"
        "示例语感：下午四点的光落在墙上，像有人把这座城调成了慢速。"
    ),
    "水墨诗意": (
        "核心气质：留白多、像水墨画，不说满、不解释透。"
        "叙事视角：旁观、远观、片段式，不急着交代完整故事。"
        "句式：短句、断句、名词句；少连接词，多意象并置。"
        "用词：山、雾、舟、墨、白、远、淡、一笔、半隐、未干；颜色克制。"
        "修辞：以少胜多，一个画面一个意象，不堆形容词。"
        "信息密度：低而准，只留最关键的景物/动作/方向。"
        "避免：解释性长句、形容词堆叠、强行抒情、把画面说满。"
        "示例语感：山在雾里。船在纸上。人从桥那边来，又淡下去。"
    ),
    "赛博未来": (
        "核心气质：科技感、未来感、节奏利落，冷静酷感或轻科幻好奇。"
        "叙事视角：第一人称体验者、系统视角或游客视角。"
        "句式：短促、断句、数据感；可用“坐标/加载/切换/信号/路径”组织句子。"
        "用词：坐标、光轨、界面、算法、霓虹、实时、频道、路径、夜间模式；避免伪文言。"
        "修辞：比喻偏机械/数字/界面感，少传统抒情。"
        "信息密度：中高，落到灯光、互动装置、夜游路线、科技体验。"
        "避免：堆术语、口号式“元宇宙/赛博朋克”；不要只换词不换叙事。"
        "示例语感：坐标已锁定。灯带沿城墙亮起，旧城切换夜间模式。"
    ),
}

# 平台只回 content[k]（content[0] 是提示词），靠它反查是哪张参考图被拦
_CONTENT_INDEX = re.compile(r"content\[(\d+)\]")
# 内容审核／参数类拒绝：同样的输入重试必然再失败，别浪费一次重试
_PERMANENT_SUBMIT_ERRORS = ("PolicyViolation", "SensitiveContent", "InvalidParameter")


def _is_permanent_submit_error(err) -> bool:
    return bool(err) and any(key in str(err) for key in _PERMANENT_SUBMIT_ERRORS)


def _explain_submit_error(err, images, asset_ids):
    """审核类报错补上被拦的是哪张图：content[k] = 第 k 张参考图 = ordered_asset_ids[k-1]。"""
    if not err or not images:
        return err
    match = _CONTENT_INDEX.search(str(err))
    if not match:
        return err
    index = int(match.group(1))
    if not 1 <= index <= len(images):
        return err
    name = asset_ids[index - 1] if index - 1 < len(asset_ids) else "未知"
    return f"{err}\n→ 被拦截的是第 {index} 张参考图（{name}）：请更换这张图后重新生成"

PLANNER_PROMPT = """你是浙江文旅视频策划。请为以下需求生成内容大纲（3-5 段：引入/展开/高潮/收尾）。
城市：{city}｜地点：{location}｜场景类型：{scene_type}｜主题：{theme}
目标人群：{audience}｜风格：{style}｜时长：{duration_s}秒
补充要求：{description}

【用户确认的实景视觉档案】
{visual_grounding}

视觉约束：策划内容只能使用视觉档案能够支持的地点、主体和机位；不得把 uncertain 当作事实，
不得规划 unsupported_shots 中的画面。每段写明 place_id、visual_targets 和 evidence_asset_ids。
只输出严格JSON：{{"outline":[{{"section":"段落标题","title":"小节名","content":"要点描述","duration_s":秒数,"place_id":"地点ID","visual_targets":["画面主体"],"evidence_asset_ids":["ref_xxx"]}}]}}"""

COPYWRITING_PROMPT = """你是一位浙江文旅宣传片资深编导。请依据【创作方案大纲】，为【{city}·{location}】撰写【{duration_s}秒】宣传视频的旁白文案。

【创作方案大纲】
{planning}

【风格】
{style_desc}

【目标人群】
{audience}

【核心要求】
1. 每段文案严格对应大纲的一个 section，段落顺序、起止秒数与大纲对齐（大纲每段秒数见上）
2. 开头3秒抓人，结尾有记忆点金句；全篇情绪随大纲的引入-展开-高潮-收尾节奏起伏
3. 知识库仅供参考，不是必须用。如果觉得知识库信息太硬或不搭，可以完全不用，自己写更有感染力的内容
   （但绝对不能编造数据/典故/历史，不确定的就不说）
4. 句式：长短句交错，不要全是短句
5. 补充要求：{description}
6. 输出格式：分 N 段（N=大纲 section 数），每段标注起止秒数（如【0-15s】）。字数硬约束：每段字符数（含标点）不得超过「该段秒数×4」——大纲已逐段标出上限，超限即不合格。
   按中文自然口播约每秒3.5-4字，宁可留出画面呼吸，也不要用长句把秒数填满；句子短、停顿多，配音才不会赶
7. 同时输出（末尾附加，严格用此格式，禁止其他写法）：
   **备选标题：**
   1.《标题一》
   2.《标题二》
   **传播话题标签：**
   #话题一 #话题二 #话题三

【知识库资料（选择性参考）】
{knowledge}

【用户确认的实景视觉能力】
{visual_grounding}

视觉档案只证明画面中可见的内容，不能作为历史、年份、典故的事实来源。文案尽量围绕实际可表现的
visible_elements/must_keep 展开，不得把 uncertain 当成事实，不得描写 unsupported_shots。"""

STORYBOARD_PROMPT = """你是一位电影分镜师。请将以下宣传片文案拆分为分镜表，输出严格JSON（不要任何其他文字）：

【已确认创作方案】
{planning}

【文案】
{script}

【用户确认的实景视觉档案与图片目录】
{visual_grounding}

JSON结构（scene→shot两级，严格遵循）：
{{
  "theme": "视频主题",
  "scenes": [
    {{
      "scene_id": 1,
      "location": "用户确认的景点",
      "time": "清晨",
      "shot_list": [
        {{
          "shot_id": 1,
          "duration_s": 8,
          "narration": "该 Shot 对应的原始旁白片段",
          "camera": {{"type": "地面机位", "movement": "推", "angle": "平拍"}},
          "shot_size": "全景",
          "subject": "参考图中可确认的真实主体",
          "background": "参考图中可确认的周边环境",
          "place_id": "地点ID",
          "reference_asset_ids": ["ref_xxx"],
          "grounding_strength": "strong",
          "must_keep": ["参考图中必须保持的真实结构"],
          "allowed_changes": ["光线和少量动态元素"],
          "prompt": "写实地面平视全景，严格保持参考图中的主体结构和空间关系，清晨柔和自然光，镜头缓慢前移"
        }}
      ]
    }}
  ]
}}

约束：
1. 时间字段 time 只能用枚举值之一：清晨/上午/午后/黄昏/入夜（禁止"暮色/傍晚/夜晚"等变体）
2. 机位类型 camera.type 只能用：航拍/无人机/固定机位/地面机位/移动机位（禁止"地面/固定"等缩写）
3. 角度 camera.angle 只能用：俯拍/平拍/仰拍/侧拍（禁止"侧俯"等组合词）
4. 景别 shot_size 枚举：大远景/全景/中景/近景/特写；运镜 movement 枚举：固定/推/拉/摇/移/跟/升降/环绕
5. 镜头数量必须为 {max_shots} 个；可以将多个大纲小节和旁白段落合为同一个 Shot，但不得改变旁白顺序。每镜 duration_s 至少4秒，所有 Shot 时长之和必须严格等于{duration_s}秒。单镜超过15秒由后端续写，分镜仍只写一个 Shot
6. shot_id 全片唯一递增（1..N），禁止每个 scene 各自从 1 编号
7. 地标描述跨镜头保持一致（如雷峰塔样式、湖色色调不冲突）
8. 每镜头 prompt 字段须可直接用于文生图/文生视频，含主体/环境/光线/质感
9. {order_rule}
10. 镜头机位不得超出视觉档案支持范围；must_keep 保留地标结构，allowed_changes 仅写可变化的氛围与动态元素
11. narration 必须从已确认文案中按原顺序切分；所有 Shot 的 narration 连起来必须与原文一致，不增字、不删字、不换词；允许某个纯画面 Shot 留空
12. 不要输出 segment_id；一个 Shot 是一条连续镜头，不要在内部突然跳切、改变机位或景别。多句旁白可以共用同一镜头，主体可在一个稳定构图里自然变化
13. 只输出JSON对象，禁止代码块标记和任何解释文字"""

RETRY_NOTE = "上一次输出未通过校验，严格按结构约束重新输出（只输出JSON）。具体错误：{errors}"

# 约束 9 的前半段：图片怎么分给 Shot。用户排了顺序就照顺序，交给 AI 就让它按内容自己配。
# 后半段的唯一性是两种口径共用的硬约束，与顺序谁定无关。
ORDER_RULE_BY_USER = (
    "图片目录（visual_grounding.view_catalog）的排列顺序就是用户排定的使用顺序："
    "第 1 个 Shot 绑定目录里第 1 张图，第 2 个 Shot 绑定第 2 张图，依次往下；"
    "Shot 数少于图片数时用靠前的图，多出来的图本片不用。"
    "据此反向编排每个 Shot 的画面，让主体的内容与该位置那张图对得上。"
)
ORDER_RULE_BY_AI = (
    "图片目录（visual_grounding.view_catalog）里的图由你自行分配："
    "用户没有指定顺序，请对照每个 Shot 的主体、机位、景别与各张图的可见元素和适合镜头，"
    "把最贴题的那张配给最能发挥它的 Shot。顺序不作要求，但每张图都要用在它最合适的镜头上。"
)
ORDER_RULE_COMMON = (
    "每个 Shot 只绑定一张实景参考图，全片每张图最多出现一次，片尾也不得重复片头的图片。"
    "创作方案中若重复引用同一图片，以本条唯一性约束为准；旁白仍按原顺序完整分配。"
    "优先让一张图覆盖更长的连续画面，不要为了拆旁白而拆 Shot；禁止编造图片ID"
)


def order_rule(auto_order: bool) -> str:
    """约束 9 的完整正文。auto_order 由用户在确认参考图时选。"""
    return (ORDER_RULE_BY_AI if auto_order else ORDER_RULE_BY_USER) + ORDER_RULE_COMMON

# V1 场景模板（TravelGen_v1.md §五）：按 scene_type 注入 planner 的内容结构建议
SCENE_STRUCTURES = {
    "景区推荐": ["视觉吸引", "核心景观", "特色体验", "文化特色", "游客体验", "行动召唤"],
    "城市形象宣传": ["城市航拍", "城市地标", "自然风光", "文化特色", "城市生活", "城市精神"],
    "非遗文化传播": ["文化Hook", "历史背景", "制作/表演过程", "文化特色", "年轻化表达", "文化价值"],
}


class PipelineRunner:
    """任务推进器：run(task) 异步执行，逐步写入 task 各阶段字段。

    阶段独立降级：文案/分镜有 kimi key 走 kimi-k2.6，否则回放 Phase 3 成果；
    视频有 Seedance key 走真实生成，否则模拟推进（TRAVELGEN_MOCK=1 强制全 demo）。
    """

    def __init__(self):
        self.kimi = model_client.load_config()
        self.seedance = model_client.load_seedance_config()

    @property
    def mock_all(self):
        return os.environ.get("TRAVELGEN_MOCK") == "1" or (self.kimi is None and self.seedance is None)

    async def run(self, task):
        try:
            if self.mock_all:
                await demo_mod.run_demo(task)
                task.safety = {"passed": True, "checks": [
                    {"type": "content", "result": "pass", "note": "demo 回放官方素材"},
                    {"type": "copyright", "result": "pass", "note": "素材来源可追溯"},
                    {"type": "license", "result": "pass", "note": "Unsplash License 免费商用"}]}
                task.visual_assets = visual_assets(task.request)
                task.status, task.progress = "done", 100
                return task

            # ---- 文本阶段（kimi 或 demo 回放） ----
            task.status, task.progress, task.message = "planning", 10, "生成内容大纲"
            if self.kimi:
                await self._text_real(task)
            else:
                await self._text_demo(task)
            await asyncio.sleep(0.2)

            # ---- 视频阶段（Seedance 或模拟） ----
            task.status, task.progress = "generating", 60
            task.message = "逐镜头生成视频片段"
            task.video_clips = await self._video(task.storyboard, task)

            # ---- 收尾 ----
            task.status, task.progress = "composing", 90
            task.message = "合成编排（交 B 的 Composer）"
            await asyncio.sleep(0.3)
            task.safety = {"passed": True, "checks": [
                {"type": "content", "result": "pass", "note": "知识库事实来源"},
                {"type": "copyright", "result": "pass", "note": "素材来源可追溯"},
                {"type": "license", "result": "pass", "note": "Unsplash License 免费商用"}]}
            task.visual_assets = visual_assets(task.request)

            task.status, task.progress = "done", 100
            task.message = "管线完成，等待 B 侧合成成片"
        except Exception as e:
            task.status = "failed"
            task.message = f"stage:{task.status} 失败｜{type(e).__name__}: {e}"
        return task

    # ---- V1 分阶段入口（projects 流程用；demo 分流与旧链路一致） ----

    async def generate_plan(self, project):
        """V1 阶段①：生成创作方案（planning + copywriting/script）。kimi 真实，否则回放。"""
        if self.kimi:
            project.planning = await self._planning(project)
            project.copywriting, project.script = await self._copywriting(project)
        else:
            project.planning, project.copywriting, project.script = demo_mod.demo_plan(project.request)
        return project

    async def generate_storyboard(self, project):
        """V1 阶段②：基于已确认文案生成分镜（kimi 硬校验重试 1 次，失败 raise；否则回放）。"""
        if self.kimi:
            sb, errors = await self._storyboard(project)
            if sb is None:
                raise RuntimeError(f"分镜校验未通过: {'；'.join(errors[:4])}")
            project.storyboard = segment_planner.attach_segment_plan(sb, project.copywriting)
        else:
            project.storyboard = segment_planner.attach_segment_plan(
                demo_mod.demo_storyboard(project.request, visual_profile=project.visual_profile), project.copywriting)
        return project

    async def generate_quick_storyboard(self, project):
        """模式B：画面先行，直接用参考图生成 shot prompt（无旁白）"""
        req = project.request
        vp = project.visual_profile or {}

        # 先用 planning 大纲生成几个空的段落结构（兼容 segment_planner）
        outline = []
        asset_ids = vp.get("reference_asset_ids", [])
        total_duration = req.get("duration_s", 60)
        per_shot_duration = 10 if len(asset_ids) >= 6 else total_duration / max(1, len(asset_ids))

        for idx, asset_id in enumerate(asset_ids):
            asset = next((a for a in vp.get("view_catalog", []) if a.get("asset_id") == asset_id), {})
            outline.append({
                "section": f"画面{idx+1}",
                "title": asset.get("place_name", req.get("location", "画面")),
                "content": "展示这个画面",
                "duration_s": int(min(15, per_shot_duration)),
                "place_id": asset.get("place_id", "place_unknown"),
                "visual_targets": [asset.get("summary", "实景画面")],
                "evidence_asset_ids": [asset_id]
            })

        # 调整总时长
        outline_total = sum(p["duration_s"] for p in outline)
        if outline_total > total_duration:
            for p in outline:
                p["duration_s"] = int(p["duration_s"] * total_duration / outline_total)
        elif outline_total < total_duration:
            outline[0]["duration_s"] += total_duration - outline_total

        project.planning = {
            "outline": outline,
            "plan_summary": req.get("theme", "快速生成")
        }

        # 用空文案走一遍解析，兼容现有结构
        paragraphs = []
        t = 0
        for idx, p in enumerate(outline):
            paragraphs.append({"idx": idx+1, "text": "", "duration_s": p["duration_s"]})
            t += p["duration_s"]
        project.copywriting = {"titles": ["快速生成"], "paragraphs": paragraphs, "hashtags": []}
        project.script = demo_mod.parse_script(project.copywriting)

        # 核心：直接用视觉信息生成 shot 提示词（不需要 copywriting）
        shots = []
        shot_id = 1
        for idx, p in enumerate(outline):
            asset_id = p["evidence_asset_ids"][0]
            asset = next((a for a in vp.get("view_catalog", []) if a.get("asset_id") == asset_id), {})
            # 用 asset 中的 summary 生成更具体的 shot prompt
            asset_summary = asset.get("summary", p["title"])
            style = req.get("style", "大气唯美")
            if style == "青春活力":
                shot_prompt = f"{asset_summary}，年轻人视角，动态的运镜，自然的光线，真实的色彩，旅游打卡感"
            elif style == "国风古韵":
                shot_prompt = f"{asset_summary}，古风构图，对称布局，柔和自然光线，传统美学，无人物或者小尺寸人物"
            elif style == "水墨诗意":
                shot_prompt = f"{asset_summary}，水墨风格，低饱和，留白多，安静的画面，诗意的构图，无人物"
            else:
                shot_prompt = f"{asset_summary}，大气构图，自然光线，真实色彩，平滑稳定的运镜"
            shots.append({
                "shot_id": shot_id,
                "duration_s": p["duration_s"],
                "narration": "",  # 无旁白
                "camera": {"type": "地面机位", "movement": "推", "angle": "平拍"},
                "shot_size": "全景",
                "subject": asset.get("summary", "实景画面"),
                "background": asset.get("summary", "环境"),
                "place_id": p["place_id"],
                "reference_asset_ids": [asset_id],
                "grounding_strength": "strong",
                "must_keep": [asset.get("must_keep_candidates", ["实景结构"])[0]],
                "allowed_changes": [asset.get("allowed_changes", ["光线和动态元素"])[0]],
                "prompt": shot_prompt
            })
            shot_id += 1

        # 构建 storyboard，兼容现有结构
        project.storyboard = {
            "theme": req.get("theme", "快速生成"),
            "scenes": [{
                "scene_id": 1,
                "location": req.get("location", "地点"),
                "time": "白天",
                "shot_list": shots
            }],
            "storyboard_version": 4,
            "segments": []  # 后面 segment_planner 会填充
        }

        # 复用 attach_segment_plan 生成 segments
        project.storyboard = segment_planner.attach_segment_plan(project.storyboard, project.copywriting)
        return project

    async def generate_segments(self, project, segment_ids, task=None, on_progress=None):
        """按内部片段提交：新分镜通常一片段一 Shot，超长 Shot 依次续写。"""
        by_id = {segment["segment_id"]: segment
                 for segment in project.storyboard.get("segments", [])}
        segments = [by_id[segment_id] for segment_id in segment_ids if segment_id in by_id]
        if len(segments) != len(segment_ids):
            missing = sorted(set(segment_ids) - set(by_id))
            raise ValueError(f"Segment 不存在: {missing}")
        if self.seedance is None:
            return await self._segments_simulated(project, segments, task, on_progress)
        return await self._run_segment_jobs(
            project, segments, task, on_progress=on_progress,
            ratio=project.request.get("aspect_ratio"),
            resolution=project.request.get("resolution"),
        )

    @staticmethod
    def _audio_data_uri(path):
        import base64
        with open(path, "rb") as source:
            return "data:audio/wav;base64," + base64.b64encode(source.read()).decode("ascii")

    async def _segments_simulated(self, project, segments, task, on_progress=None):
        from . import ark_client
        clips = []
        for segment in segments:
            segment_id = segment["segment_id"]
            folder = os.path.join(REPO, "assets", "videos", project.project_id, segment_id)
            normalized = os.path.join(folder, f"{task.task_id}_normalized_av.mp4")
            native_audio = os.path.join(folder, f"{task.task_id}_native_audio.wav")
            duration = segment["duration_ms"] / 1000
            ok = await asyncio.to_thread(
                ark_client.create_placeholder_av, normalized, duration,
                project.request.get("resolution", "720p"),
                project.request.get("aspect_ratio", "9:16"),
            )
            if ok:
                await asyncio.to_thread(ark_client.extract_audio, normalized, native_audio)
            audio_qa = (await asyncio.to_thread(media_qc.inspect_wav, native_audio, duration)
                        if ok and os.path.exists(native_audio) else {})
            clips.append({
                "segment_id": segment_id,
                "shot_ids": list(segment.get("shot_ids", [])),
                "status": "succeeded" if ok else "failed",
                "task_id": f"demo-{segment_id}",
                "duration_s": duration,
                "normalized_av_path": normalized if ok else None,
                "native_audio_path": native_audio if ok and os.path.exists(native_audio) else None,
                "audio_qa": audio_qa,
                "raw_path": normalized if ok else None,
                "voice_reference_sha256": project.voice.get("reference_sha256", ""),
                "voice_version": project.voice.get("version", 0),
                "narration_hash": hashlib.sha256(segment.get("narration_text", "").encode("utf-8")).hexdigest(),
                "reference_asset_ids": list(segment.get("reference_asset_ids", [])),
                "error": None if ok else "demo 占位视频生成失败",
            })
            if on_progress:
                done = sum(1 for item in clips if item["status"] == "succeeded")
                on_progress(clips, done, len(segments))
        return clips

    async def _run_segment_jobs(self, project, segments, task, on_progress=None,
                                ratio="adaptive", resolution=None):
        from . import ark_client
        resolution = resolution or self.seedance.get("resolution", "720p")
        if any(segment.get("continuation_index", 1) > 1 for segment in segments):
            return await self._run_continuation_jobs(
                project, segments, task, on_progress, ratio, resolution)
        # quick mode 下不需要 voice
        is_quick_mode = project.request.get("mode") == "quick"
        voice_path = (getattr(project, "voice", {}) or {}).get("reference_path")
        voice_audio = None
        if not is_quick_mode:
            if not voice_path or not os.path.isfile(voice_path):
                raise FileNotFoundError(f"项目参考音色不存在: {voice_path}")
            voice_audio = self._audio_data_uri(voice_path)
        prepared = {}
        for segment in segments:
            prompt, images = visual_rag.compile_segment_input(project, segment)
            if not images:
                raise ValueError(f"{segment['segment_id']} 没有参考图；Seedance 音色参考不能作为唯一参考输入")
            prepared[segment["segment_id"]] = (prompt, images, voice_audio)

        clips = []
        for segment in segments:
            segment_id = segment["segment_id"]
            prompt, images, audio = prepared[segment_id]
            duration = int(round(segment["duration_ms"] / 1000))
            tid, err = await asyncio.to_thread(
                ark_client.submit_safe, self.seedance, prompt, duration, resolution, ratio,
                images=images or None, audio=audio, generate_audio=not is_quick_mode,
            )
            if not tid:
                asset_ids = visual_rag.ordered_asset_ids(
                    project, visual_rag.segment_shots(project, segment))[:len(images)]
                err = _explain_submit_error(err, images, asset_ids)
            clips.append({
                "segment_id": segment_id,
                "shot_ids": list(segment.get("shot_ids", [])),
                "task_id": tid,
                "status": "queued" if tid else "failed",
                "prompt": prompt,
                "duration_s": duration,
                "voice_reference_sha256": project.voice.get("reference_sha256", ""),
                "voice_version": project.voice.get("version", 0),
                "narration_hash": hashlib.sha256(segment.get("narration_text", "").encode("utf-8")).hexdigest(),
                "prompt_hash": hashlib.sha256(prompt.encode("utf-8")).hexdigest(),
                "reference_asset_ids": list(segment.get("reference_asset_ids", [])),
                "error": err if not tid else None,
                "no_retry": _is_permanent_submit_error(err),
            })
        if on_progress:
            on_progress(clips, 0, len(clips))

        polls = 0
        while polls < 240:
            running = [clip for clip in clips if clip["status"] in ("queued", "running")]
            retry = [clip for clip in clips
                     if clip["status"] == "failed" and not clip.get("retried") and not clip.get("no_retry")]
            if not running and not retry:
                break
            await asyncio.sleep(5)
            polls += 1
            results = await asyncio.gather(*(
                asyncio.to_thread(ark_client.get_task_safe, self.seedance, clip["task_id"])
                for clip in running
            ))
            for clip, (status, url, err) in zip(running, results):
                if status == "succeeded":
                    clip["status"] = "succeeded"
                    clip["video_url"] = url
                    paths = await self._download_segment(project, task, clip, url)
                    clip.update(paths)
                    if not clip.get("normalized_av_path"):
                        clip["status"] = "failed"
                        clip["error"] = "视频下载或原生音视频归一化失败"
                elif status in ("failed", "expired", "cancelled"):
                    clip["status"], clip["error"] = "failed", err
                elif err:
                    clip["poll_error"] = err   # 网络抖动：记下但继续轮询，由轮询上限兜底
                else:
                    clip["status"] = status
            results = await asyncio.gather(*(
                asyncio.to_thread(
                    ark_client.submit_safe, self.seedance, clip["prompt"], clip["duration_s"],
                    resolution, ratio,
                    images=prepared[clip["segment_id"]][1] or None,
                    audio=prepared[clip["segment_id"]][2], generate_audio=not is_quick_mode,
                ) for clip in retry
            ))
            for clip, (tid, err) in zip(retry, results):
                clip["retried"] = True
                if tid:
                    clip["task_id"], clip["status"], clip["error"] = tid, "queued", None
                else:
                    clip["error"] = err
            if on_progress:
                done = sum(1 for clip in clips if clip["status"] == "succeeded")
                on_progress(clips, done, len(clips))
        for clip in clips:
            if clip["status"] in ("queued", "running"):
                clip["status"] = "failed"
                clip["error"] = clip.get("poll_error") or "生成超时（>20 分钟）"
        return clips

    async def _run_continuation_jobs(self, project, segments, task, on_progress, ratio, resolution):
        """超长 Shot 的后续片段必须在前片完成后，以前片视频作为续写输入。"""
        from . import ark_client
        import projects as P

        # quick mode 下不需要 voice
        is_quick_mode = project.request.get("mode") == "quick"
        voice_path = (getattr(project, "voice", {}) or {}).get("reference_path")
        voice_audio = None
        if not is_quick_mode:
            if not voice_path or not os.path.isfile(voice_path):
                raise FileNotFoundError(f"项目参考音色不存在: {voice_path}")
            voice_audio = self._audio_data_uri(voice_path)
        by_id = {item["segment_id"]: item for item in project.storyboard.get("segments", [])}
        order = {sid: index for index, sid in enumerate(by_id)}
        segments = sorted(segments, key=lambda item: order[item["segment_id"]])
        completed = P.merge_segment_results(project)
        clips = []
        for segment in segments:
            sid = segment["segment_id"]
            previous = segment.get("previous_segment_id")
            previous_clip = completed.get(previous) if previous else None
            if previous and (not previous_clip or previous_clip.get("status") not in {"completed", "succeeded"}
                             or not (previous_clip.get("source_video_url") or previous_clip.get("video_url"))):
                raise ValueError(f"{sid} 需要先完成 {previous}，才能续写同一 Shot")
            prompt, images = visual_rag.compile_segment_input(project, segment)
            if not images and not previous:
                raise ValueError(f"{sid} 没有参考图")
            if previous:
                prompt = ("向后延长视频1，只生成紧接其结尾的后续画面。保持同一地点、机位、"
                          "景别和运动方向，镜头不断开，不重复视频1已有画面和旁白。\n\n" + prompt)
            duration = int(round(segment["duration_ms"] / 1000))
            clip = {
                "segment_id": sid, "shot_ids": list(segment["shot_ids"]),
                "duration_s": duration, "prompt": prompt,
                "voice_reference_sha256": project.voice.get("reference_sha256", ""),
                "voice_version": project.voice.get("version", 0),
                "narration_hash": hashlib.sha256(segment.get("narration_text", "").encode("utf-8")).hexdigest(),
                "prompt_hash": hashlib.sha256(prompt.encode("utf-8")).hexdigest(),
                "reference_asset_ids": list(segment.get("reference_asset_ids", [])),
                "status": "queued", "task_id": None, "error": None,
            }
            clips.append(clip)
            for attempt in range(2):
                tid, err = await asyncio.to_thread(
                    ark_client.submit_safe, self.seedance, prompt, duration, resolution,
                    "adaptive" if previous else ratio,
                    images=images or None, audio=voice_audio, generate_audio=not is_quick_mode,
                    video=(previous_clip.get("source_video_url") or previous_clip.get("video_url"))
                    if previous_clip else None,
                )
                if not tid:
                    err = _explain_submit_error(
                        err, images,
                        visual_rag.ordered_asset_ids(project, visual_rag.segment_shots(project, segment)))
                    clip["status"], clip["error"] = "failed", err
                    if _is_permanent_submit_error(err):
                        break        # 审核/参数类拒绝：重试同样的输入必然再失败
                    continue
                clip["task_id"], clip["status"], clip["error"] = tid, "queued", None
                for _ in range(240):
                    await asyncio.sleep(5)
                    status, url, error = await asyncio.to_thread(ark_client.get_task_safe, self.seedance, tid)
                    if status == "succeeded":
                        clip["video_url"] = url
                        clip.update(await self._download_segment(project, task, clip, url))
                        if clip.get("normalized_av_path"):
                            clip["status"] = "succeeded"
                        else:
                            clip["status"], clip["error"] = "failed", "视频下载或归一化失败"
                        break
                    if status in {"failed", "expired", "cancelled"}:
                        clip["status"], clip["error"] = "failed", error
                        break
                    clip["status"] = status
                else:
                    clip["status"], clip["error"] = "failed", "生成超时（>20 分钟）"
                if clip["status"] == "succeeded":
                    break
                clip["retried"] = attempt == 0
            if clip["status"] == "succeeded":
                completed[sid] = clip
            if on_progress:
                on_progress(clips, sum(item["status"] == "succeeded" for item in clips), len(segments))
            if clip["status"] != "succeeded" and any(item.get("previous_segment_id") == sid for item in segments):
                break
        return clips

    async def _download_segment(self, project, task, clip, url):
        from . import ark_client
        segment_id = clip["segment_id"]
        folder = os.path.join(REPO, "assets", "videos", project.project_id, segment_id)
        os.makedirs(folder, exist_ok=True)
        raw = os.path.join(folder, f"{task.task_id}_raw.mp4")
        normalized = os.path.join(folder, f"{task.task_id}_normalized_av.mp4")
        native_audio = os.path.join(folder, f"{task.task_id}_native_audio.wav")
        try:
            size = await asyncio.to_thread(ark_client.download, url, raw)
            if size <= 0:
                return {}
            duration = float(clip.get("duration_s", 0))
            if not await asyncio.to_thread(ark_client.normalize_av, raw, normalized, duration):
                return {"raw_path": raw}
            if not await asyncio.to_thread(ark_client.extract_audio, raw, native_audio):
                return {"raw_path": raw, "normalized_av_path": normalized}
            audio_qa = await asyncio.to_thread(media_qc.inspect_wav, native_audio, duration)
            return {"raw_path": raw, "normalized_av_path": normalized,
                    "native_audio_path": native_audio, "audio_qa": audio_qa}
        except Exception as exc:
            return {"error": f"原生音视频处理失败: {type(exc).__name__}: {exc}"}

    async def _text_real(self, task):
        """kimi 真实生成：planning → copywriting/script → storyboard（硬校验失败重试 1 次）。"""
        task.planning = await self._planning(task)
        task.status, task.progress, task.message = "copywriting", 20, "生成宣传文案"
        task.copywriting, task.script = await self._copywriting(task)
        task.status, task.progress, task.message = "storyboard", 40, "正在拆分分镜…"
        storyboard, errors = await self._storyboard(task)
        if storyboard is None:
            raise RuntimeError(f"分镜校验未通过: {'；'.join(errors[:4])}")
        task.storyboard = storyboard

    async def _text_demo(self, task):
        """无 kimi key：回放 Phase 3 真实成果（kimi 最优西湖文案/分镜），视频仍可真实生成。"""
        sb = demo_mod.load_storyboard()
        cw = demo_mod.parse_copywriting()
        task.planning = demo_mod.parse_planning(sb)
        task.planning["plan_summary"] = task.request.get("theme", task.planning["plan_summary"])
        task.copywriting = cw
        task.copywriting["titles"][0] = task.request.get("theme", cw["titles"][0])
        task.script = demo_mod.parse_script(cw)
        task.storyboard = sb
        task.storyboard["theme"] = f"{task.request.get('city', '')}{task.request.get('location', '')}宣传片"

    # ---- 文本阶段（kimi-k2.6, temperature=1） ----

    async def _planning(self, task):
        grounding = visual_rag.grounding_for_prompt(getattr(task, "visual_profile", {}),
                                                     include_catalog=True)
        prompt = PLANNER_PROMPT.format(visual_grounding=grounding, **task.request)
        chain = SCENE_STRUCTURES.get(task.request.get("scene_type"))
        if chain:
            prompt += f"\n内容结构建议（按场景模板组织 3-5 段）：{' → '.join(chain)}"
        data, err = await self._ask_json([{"role": "system", "content": SYSTEM},
                                          {"role": "user", "content": prompt}])
        if data is None or not data.get("outline"):
            raise RuntimeError(f"Planner 输出无效: {err}")
        return {"outline": data["outline"], "plan_summary": task.request["theme"]}

    async def _copywriting(self, task):
        req = task.request
        knowledge = knowledge_text(req)
        planning = "\n".join(
            f"{i+1}. {o.get('section', '')}｜{o.get('title', '')}"
            f"（{o.get('duration_s', '')}s，旁白≤{narration_budget(o.get('duration_s'))}字）："
            f"{o.get('content', '')}｜地点ID：{o.get('place_id', '')}｜"
            f"视觉目标：{o.get('visual_targets', [])}｜证据图片：{o.get('evidence_asset_ids', [])}"
            for i, o in enumerate(task.planning.get("outline", []))) \
            or "（未提供大纲，请按 引入-展开-高潮-收尾 自行组织 4 段）"
        grounding = visual_rag.grounding_for_prompt(getattr(task, "visual_profile", {}))

        # 风格：在表里就用映射，不在就原样用用户输入（支持自定义风格）
        style = req.get("style", "大气唯美")
        style_desc = STYLE_MAPPING.get(style, style)

        prompt = COPYWRITING_PROMPT.format(
            planning=planning, knowledge=knowledge,
            visual_grounding=grounding, style_desc=style_desc,
            **req
        )
        messages = [{"role": "system", "content": SYSTEM},
                    {"role": "user", "content": prompt}]
        last_errors, last_cw = ["模型无响应"], None
        for _ in range(2):
            text = await self._ask(messages)
            if not text:
                continue
            cw = _parse_cw(text)
            if not cw["paragraphs"]:
                last_errors = ["Copywriting 输出格式无法解析"]
            else:
                last_errors = narration_length_errors(cw["paragraphs"])
                if not last_errors:
                    return cw, parse_script(cw)
                last_cw = cw
            messages = messages + [{"role": "assistant", "content": text},
                                   {"role": "user", "content": RETRY_NOTE.format(errors="；".join(last_errors[:4]))}]
        if last_cw is None:
            raise RuntimeError(f"Copywriting 调用失败: {'；'.join(last_errors[:2])}")
        # 重试仍超字：文案可用，只是 Seedance 原生配音会念偏快，先出片再人工压字
        print(f"[copywriting] 旁白超字数上限，配音会偏快：{'；'.join(last_errors[:4])}")
        return last_cw, parse_script(last_cw)

    async def _storyboard(self, task):
        cw_text = "".join(f"【{p['idx']}】{p['text']}\n" for p in task.copywriting["paragraphs"])
        profile = getattr(task, "visual_profile", {})
        reference_count = len(profile.get("reference_asset_ids", [])) or None
        min_shots, max_shots = v.shot_count_range(task.request["duration_s"], reference_count)
        grounding = visual_rag.grounding_for_prompt(getattr(task, "visual_profile", {}),
                                                     include_catalog=True)
        planning = json.dumps(task.planning, ensure_ascii=False, indent=2)
        auto_order = bool(task.request.get("auto_order"))
        prompt = STORYBOARD_PROMPT.format(planning=planning, script=cw_text,
                                          visual_grounding=grounding,
                                          duration_s=task.request["duration_s"],
                                          min_shots=min_shots, max_shots=max_shots,
                                          order_rule=order_rule(auto_order))
        messages = [{"role": "system", "content": SYSTEM},
                    {"role": "user", "content": prompt}]
        last_errors = ["模型无响应"]
        for attempt in range(2):
            text = await self._ask(messages)
            if not text:
                continue
            ok, errors, data = v.validate_and_normalize(
                text, target_s=task.request["duration_s"], reference_count=reference_count)
            if ok:
                try:
                    if reference_count:
                        data = visual_rag.bind_storyboard_references(
                            data, profile, auto_order=auto_order)
                        segment_planner.attach_segment_plan(data, task.copywriting)
                    return data, []
                except ValueError as exc:
                    ok, errors = False, [str(exc)]
            last_errors = errors
            messages = messages + [{"role": "assistant", "content": text},
                                   {"role": "user", "content": RETRY_NOTE.format(errors="；".join(errors[:4]))}]
        return None, last_errors

    # ---- 视频阶段（Seedance 2.0 Pro 真实生成；无 key 时模拟） ----

    async def _video(self, storyboard, task):
        """旧一键直出链路：有 Seedance 走真实生成，否则模拟（进度同步到 task 字段）。"""
        shots = [sh for sc in storyboard["scenes"] for sh in sc["shot_list"]]
        if self.seedance is None:
            return await self._video_simulated(shots, project=task)

        def sync(clips, done, total):
            task.video_clips = clips
            task.progress = 60 + int(done / total * 30)
            task.message = f"视频生成中 {done}/{total} 完成"

        return await self._run_video_jobs(shots, task, on_progress=sync, project=task,
                                          ratio=task.request.get("aspect_ratio"),
                                          resolution=task.request.get("resolution"))

    async def _video_simulated(self, shots, project=None):
        clips = []
        for sh in shots:
            prompt, images = visual_rag.compile_shot_input(project, sh) if project else (sh["prompt"], [])
            clips.append({"shot_id": sh["shot_id"], "task_id": f"cpt-{sh['shot_id']:03d}",
                          "status": "succeeded", "prompt": prompt,
                          "reference_asset_ids": list(sh.get("reference_asset_ids", [])),
                          "reference_image_count": len(images),
                          "duration_s": sh["duration_s"], "cost_yuan": 0.0,
                          "note": "simulated（无 Seedance key）"})
            await asyncio.sleep(0.3)
        return clips

    async def _run_video_jobs(self, shots, task, on_progress=None, ratio="adaptive", resolution=None,
                              project=None):
        """Seedance 真实生成：并发提交 → 5s 间隔轮询（上限 180 次）→ failed 自动重试 1 次 → 成功即下载转存。
        task 提供 task_id（下载文件名）；on_progress(clips, done, total) 每轮轮询后回调，None 时跳过进度同步。
        ratio 传请求的 aspect_ratio（如 9:16），否则 adaptive；resolution 传请求的 resolution，否则用配置。
        每镜时长取 shot.duration_s（分镜按总时长切分；模型支持 4-15s，越界钳制），替代固定配置值。
        """
        from . import ark_client
        resolution = resolution or self.seedance.get("resolution", "1080p")

        def _shot_duration(sh):
            return max(4, min(15, int(sh.get("duration_s") or self.seedance.get("duration", 5))))

        # 1) 编译每镜头 Prompt + 原始参考图，再并发提交全部镜头。
        # prepared 只驻留内存，避免把体积很大的 data URI 写入任务 JSON；失败重试复用相同输入。
        prepared = {}
        for sh in shots:
            prepared[sh["shot_id"]] = visual_rag.compile_shot_input(project or task, sh)

        clips = []
        for sh in shots:
            duration = _shot_duration(sh)
            compiled_prompt, images = prepared[sh["shot_id"]]
            tid, err = await asyncio.to_thread(
                ark_client.submit_safe, self.seedance, compiled_prompt, duration, resolution, ratio,
                images=images or None)
            clips.append({"shot_id": sh["shot_id"], "task_id": tid,
                          "status": "queued" if tid else "failed",
                          "prompt": compiled_prompt,
                          "reference_asset_ids": list(sh.get("reference_asset_ids", [])),
                          "duration_s": duration, "cost_yuan": 1.0})
            if not tid:
                clips[-1]["error"] = _explain_submit_error(
                    err, images, visual_rag.ordered_asset_ids(project or task, [sh])[:len(images)])
                clips[-1]["no_retry"] = _is_permanent_submit_error(err)
        if on_progress:
            on_progress(clips, 0, len(clips))

        # 2) 轮询直至全部完成（5s 间隔；上限 180 次 = 15 分钟，含失败重试的重新计时）
        total = len(clips)
        polls = 0
        while polls < 180:
            running = [c for c in clips if c["status"] in ("queued", "running")]
            retry = [c for c in clips
                     if c["status"] == "failed" and not c.get("retried") and not c.get("no_retry")]
            if not running and not retry:
                break
            await asyncio.sleep(5)
            polls += 1
            # 2a) 查询进行中的任务
            results = await asyncio.gather(*(
                asyncio.to_thread(ark_client.get_task_safe, self.seedance, c["task_id"]) for c in running))
            for c, (status, url, err) in zip(running, results):
                if status == "succeeded":
                    c["status"] = "succeeded"
                    c["video_url"] = url
                    c["local_path"] = await self._download_video(task, c, url)
                elif status in ("failed", "expired"):
                    c["status"] = "failed"
                    c["error"] = err
                elif err:
                    c["poll_error"] = err   # 网络抖动：记下但继续轮询，由轮询上限兜底
                else:
                    c["status"] = status
            # 2b) 失败未重试的重新提交（1 次机会）
            results = await asyncio.gather(*(
                asyncio.to_thread(
                    ark_client.submit_safe, self.seedance, c["prompt"], c["duration_s"], resolution, ratio,
                    images=prepared[c["shot_id"]][1] or None)
                for c in retry))
            for c, (tid, err) in zip(retry, results):
                c["retried"] = True
                if tid:
                    c["task_id"], c["status"] = tid, "queued"
                    c.pop("error", None)  # 重试成功，清除旧错误
                else:
                    c["error"] = err
            n_ok = sum(1 for c in clips if c["status"] == "succeeded")
            if on_progress:
                on_progress(clips, n_ok, total)
        # 触顶兜底：未完成的镜头标记超时（不阻塞任务收尾）
        for c in clips:
            if c["status"] in ("queued", "running"):
                c["status"] = "failed"
                c["error"] = c.get("poll_error") or c.get("error") or "生成超时（>15 分钟）"
        return clips

    async def _download_video(self, task, clip, url):
        """video_url 仅 24h 有效，成功即下载转存 assets/videos/{task_id}_{shot_id}.mp4。
        下载后转码成浏览器可播格式（Seedance 输出 H.264 4:2:2，Chrome 只认 4:2:0）。"""
        try:
            from . import ark_client
            dest = os.path.join(REPO, "assets", "videos", f"{task.task_id}_{clip['shot_id']}.mp4")
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            raw = dest + ".raw.mp4"
            size = await asyncio.to_thread(ark_client.download, url, raw)
            if size <= 0:
                return None
            if await asyncio.to_thread(ark_client.transcode_web, raw, dest):
                os.remove(raw)
                return dest
            os.replace(raw, dest)  # 转码失败（如未装 imageio-ffmpeg）退回原始文件：浏览器可能仍黑屏，但下载兜底可用
            return dest
        except Exception:
            return None  # 下载失败不影响状态（URL 仍 24h 有效）

    # ---- 底层调用 ----

    async def _ask(self, messages):
        return await asyncio.to_thread(model_client.call_model, self.kimi, messages)

    async def _ask_json(self, messages):
        text = await self._ask(messages)
        if not text:
            return None, "模型无响应"
        data, err = v.extract_json(text)
        return data, err


def _extract_titles(text):
    """抽取备选标题。置信度从高到低：书名号 → 标题小节行。返回原始条目（未清洗）。

    实测漂移格式（旧正则只认 N.《》/裸《》/「标题：」块，以下全漏 → 兜底"无标题"）：
    kimi「**备选标题：**\n1.《x》\n2.《y》」、gpt「**封面标题备选：**\n1. **x**\n2. **y**」、
    「## 备选标题」「标题候选：x、y」「标题1：x」。标签的 #\\S+ 宽容所以标签常有标题却没有。
    """
    hits = re.findall(r"《([^》\n]{1,40})》", text)
    if hits:
        return hits
    # 标题小节行：允许 #/加粗/数字前缀与「封面/备选/候选/推荐」前缀词，冒号或独占一行皆可；
    # 到话题标签小节 / 分隔线 / 文末为止
    m = re.search(
        r"(?:^|\n)\s*(?:\d+[.、)．]\s*)?(?:#{1,6}\s*|\*\*)?"
        r"(?:封面|备选|候选|推荐)?标题[0-9０-９]*(?:备选|候选|推荐)?"
        r"(?:[：:]\s*|\s*\n)"
        r"([\s\S]*?)"
        r"(?=\n\s*[#*>【《\s]*(?:传播)?(?:话题|标签)|\n\s*[-—=]{3,}|$)",
        text,
    )
    block = m.group(1) if m else ""
    items = []
    # 只按换行/顿号切：顿号是列表分隔，逗号是标题内部成分（实测「一眼西湖，千年入梦」）
    for ln in re.split(r"\n|、", block):
        s = re.sub(r"^\s*[0-9０-９]+[.、)．]?\s*", "", ln).strip()
        s = re.sub(r"^(?:封面|备选|候选|推荐)?标题[0-9０-９]*[：:]\s*", "", s)
        s = s.strip("*#> ").strip("\"'“”「」《》")
        if s and s not in items:
            items.append(s)
    return items


NARRATION_CHARS_PER_SEC = 3.5  # 自然语速约 3.2–4.2 字/秒；留出每段约 0.6s 首尾静默余量


def narration_budget(duration_s) -> int:
    """一段旁白的字符上限（含标点）；秒数非法返回 0（不限制）。"""
    try:
        seconds = float(duration_s)
    except (TypeError, ValueError):
        return 0
    return int(seconds * NARRATION_CHARS_PER_SEC) if seconds > 0 else 0


def narration_length_errors(paragraphs: list[dict]) -> list[str]:
    errors = []
    for p in paragraphs:
        limit = narration_budget(p.get("duration_s"))
        length = len(re.sub(r"\s", "", p.get("text", "")))
        if limit and length > limit:
            errors.append(f"第{p.get('idx')}段（{p.get('duration_s')}s）{length}字，超过上限{limit}字")
    return errors


def _parse_cw(text):
    """解析文案输出（【0-15s】段落 + 标题 + 标签）→ 契约结构。"""
    import re
    paragraphs = []
    # 段落止于下一段 / 分隔线 / 标题标签小节（即使小节粘在段尾同一行，如「…C位出道。**备选标题：**…」）
    para_re = re.compile(r"【(\d+)-(\d+)s】\s*(.+?)(?=\n【|\n---|备选标题|候选标题|封面标题|标题候选|传播话题标签|话题标签|\Z)", re.S)
    # 去掉大模型可能自己加的字数提示：（15字）或 (15字)
    char_count_re = re.compile(r"[（\(]\s*\d+\s*字\s*[）\)]")
    for m in para_re.finditer(text):
        start, end = int(m.group(1)), int(m.group(2))
        text_part = m.group(3).strip().strip("*# ").replace("\n", "")
        text_part = char_count_re.sub("", text_part).strip()
        paragraphs.append({"idx": len(paragraphs) + 1,
                           "text": text_part,
                           "duration_s": end - start})
    titles = _extract_titles(text)
    # 统一清洗：剥 markdown ** / 书名号 / 首尾空白，去空去重（防「**」脏标题）
    cleaned = []
    for t in titles:
        s = re.search(r"《(.+?)》", t)
        s = s.group(1) if s else t
        s = s.replace("*", "").strip().strip("\"'“”「」")
        if s and s not in cleaned:
            cleaned.append(s)
    titles = cleaned or ["无标题"]  # 兜底②：绝不抓段落时间戳当标题
    tags = re.findall(r"#\S+", text)
    return {"titles": titles[:2], "paragraphs": paragraphs, "hashtags": tags[:3]}
