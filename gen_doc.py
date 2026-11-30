# -*- coding: utf-8 -*-
"""生成《TravelGen 文字稿梳理》Word 文档。"""
from docx import Document
from docx.shared import Pt, RGBColor
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml.ns import qn

ACCENT = RGBColor(0x1F, 0x4E, 0x79)   # 深蓝
GREY = RGBColor(0x59, 0x59, 0x59)


def set_run(run, size=10.5, bold=False, color=None, font="微软雅黑"):
    run.font.name = font
    run._element.rPr.rFonts.set(qn("w:eastAsia"), font)
    run.font.size = Pt(size)
    run.font.bold = bold
    if color is not None:
        run.font.color.rgb = color


def heading(doc, text, level=1):
    p = doc.add_heading("", level=level)
    r = p.add_run(text)
    set_run(r, size={0: 20, 1: 15, 2: 12.5, 3: 11.5}[level], bold=True, color=ACCENT)
    return p


def body(doc, text, size=10.5, bold=False, color=None, space_after=6):
    p = doc.add_paragraph()
    p.paragraph_format.space_after = Pt(space_after)
    p.paragraph_format.line_spacing = 1.35
    r = p.add_run(text)
    set_run(r, size=size, bold=bold, color=color)
    return p


def bullet(doc, text, size=10.5):
    p = doc.add_paragraph(style="List Bullet")
    p.paragraph_format.space_after = Pt(3)
    p.paragraph_format.line_spacing = 1.3
    r = p.add_run(text)
    set_run(r, size=size)
    return p


def num(doc, text, size=10.5):
    p = doc.add_paragraph(style="List Number")
    p.paragraph_format.space_after = Pt(3)
    p.paragraph_format.line_spacing = 1.3
    r = p.add_run(text)
    set_run(r, size=size)
    return p


doc = Document()
# 页面基础字体
style = doc.styles["Normal"]
style.font.name = "微软雅黑"
style.font.size = Pt(10.5)
style.element.rPr.rFonts.set(qn("w:eastAsia"), "微软雅黑")

# ============ 封面标题 ============
title = doc.add_paragraph()
title.alignment = WD_ALIGN_PARAGRAPH.CENTER
r = title.add_run("TravelGen\n面向浙江文旅传播的 AIGC 城市短视频自动生成系统\n—— 文字稿梳理 ——")
set_run(r, size=18, bold=True, color=ACCENT)
title.paragraph_format.space_after = Pt(6)

sub = doc.add_paragraph()
sub.alignment = WD_ALIGN_PARAGRAPH.CENTER
r = sub.add_run("赛题：揭榜挂帅赛（JBGS-2026-01）｜发榜单位：中国移动通信集团浙江有限公司")
set_run(r, size=10.5, color=GREY)
sub.paragraph_format.space_after = Pt(14)

# ============ 一、项目概述 ============
heading(doc, "一、项目概述与赛题对标", 1)
body(doc, "本系统（TravelGen）面向浙江省文旅数字化传播的真实需求，构建了一套「一句话需求 → 完整短视频」的端到端 AIGC 自动生成系统。用户只需输入城市/景点名称、传播主题、目标人群、视频风格、时长等需求，系统即可自动完成创作方案、旁白文案、视频脚本、实景参考图、分镜画面、AI 配音、背景音乐与成片合成的全流程，直接产出可发布、可编辑、可导出的文旅短视频。")
body(doc, "项目精准对标赛题《面向浙江文旅传播的 AIGC 城市短视频自动生成系统》的四项评分维度：场景完整性与应用价值（25%）、AIGC 生成效果（30%）、技术方案与创新性（25%）、系统体验与作品完整度（20%）。全文以「工作台整体流程」「Agent 模式与 RAG」「创新点」三个重点展开梳理。")

# ============ 二、系统总体架构 ============
heading(doc, "二、系统总体架构", 1)
body(doc, "系统采用「前后端分离 + 多模型编排」的架构：前端为 Vue 3 单页应用，提供工作台与 Agent 对话双入口；后端为 FastAPI 服务，以「项目状态机 + 后台协程」为核心，统一编排文本、视觉、检索、视频等多类大模型能力。")
bullet(doc, "文本生成：kimi-k2.6 大模型，承担总导演（Director）、撰稿人（Writer）、分镜师（Storyboarder）等角色化创作。")
bullet(doc, "视觉理解：豆包多模态视觉模型（VLM），对实景参考图做结构化观察与质量判定，并自动为图片素材库打标。")
bullet(doc, "图像检索：百度千帆 AI Search 按镜头需求搜图，结合自建图片素材库的多模态向量召回（图片 RAG）。")
bullet(doc, "视频生成：火山方舟 Seedance 2.5 视频模型，以「实景参考图 + 参考音色 + 旁白」为输入，逐镜头生成原生音视频。")
bullet(doc, "音色与配乐：预设音色库 + Seedance 自定义音色生成 + 用户上传音色；Mixkit 免费商用曲库 + AI 选曲建议。")
bullet(doc, "知识底座：浙江文旅知识库（16 处地标、46 张视觉锚点图，事实与授权可追溯）+ 可自动沉淀的图片素材库。")
bullet(doc, "工程保障：状态落盘（重启不丢）、限流退避、多 Key 切换、并发控制、内容安全与版权合规检查、无 Key 的 demo 回放模式。")

# ============ 三、工作台整体流程 ============
heading(doc, "三、重点一：工作台整体流程（输入 → 方案 → 实景参考 → 成片）", 1)
body(doc, "工作台把一条宣传片的制作拆成 8 个「可确认、可修改、可回退」的阶段，每个阶段都会产出一张可编辑卡片。用户在每一步都能人工介入确认或修改，再由系统确定性推进，既保留 AI 的自动生成效率，又保证最终成片的可控性。")

heading(doc, "3.1 输入与创作参数", 2)
body(doc, "用户可通过 Agent 自然语言对话（推荐）或工作台表单输入创作需求。系统将需求收敛为结构化的创作参数：城市、地点、场景类型（城市形象宣传 / 景区推荐 / 节庆活动推广 / 非遗文化传播 / 打卡视频等 6 类）、主题为必填项；目标人群、视频风格（大气唯美 / 国风古韵 / 水墨诗意等 6 种）、时长、画幅、分辨率、配音语种、创作模式（story 完整故事 / quick 仅画面）等为选填项，未填时用合理默认值补齐。")

heading(doc, "3.2 方案生成（Plan）", 2)
body(doc, "「总导演」角色根据创作参数与浙江文旅知识库，生成创作方案，包含三部分：内容大纲（outline，分段标题与时长）、镜头需求清单（shot_wishlist，每个镜头的主体 / 景别 / 时间）、全片视觉风格卡（visual_style_bible）。用户确认或修改方案后，系统据此驱动后续搜图与分镜，保证「镜头需求 → 搜图 → 分镜」全链路一致。")

heading(doc, "3.3 实景参考图（真实不幻觉的关键）", 2)
body(doc, "这是本系统最核心的一环：先「找真图、认真景」，再基于真景生成，从根源上避免文旅视频「看起来不像真实景点」的通病。流程分四步：")
num(doc, "按镜头需求搜图：Director 为每个镜头生成搜索词，系统通过百度千帆 AI Search 逐镜头检索实景图（镜头间并行，带并发上限）。")
num(doc, "VLM 质量筛选：视觉模型对候选图做质量判定，自动剔除水印、低质、拼贴、与旅游实景不符的图片；不足 6 张时自动换词补搜。")
num(doc, "图片 RAG 召回：从自建图片素材库按镜头画面内容做多模态向量检索，召回语义最匹配的历史实景图，与搜索候选并列供选择。")
num(doc, "用户确认：按镜头分组展示候选图，用户逐镜头确认（一图一镜，最多 8 张），用户自己上传的照片可优先排在候选前列。")

heading(doc, "3.4 视觉理解（VLM 观察）", 2)
body(doc, "用户确认的参考图经内容寻址落盘后，逐张送入 VLM 做结构化「视觉观察」：提取可见元素、空间布局、建筑材质、机位视角、光影季节，并给出可辨识的稳定特征（must_keep）、可自由设计的部分（allowed_changes）、仅凭该图无法可靠生成的视角（unsupported_shots）以及质量判定。这些观察结果汇总成「景点视觉档案（PlaceVisualProfile）」，成为后续文案与分镜的视觉事实依据，每一条都保留证据来源（对应哪张参考图）。")

heading(doc, "3.5 旁白文案与分镜", 2)
body(doc, "「撰稿人」基于视觉档案 + 知识库事实 + 风格卡，生成备选标题、话题标签与分段旁白，旁白长度按语速预算自动约束（自然语速约 3.5 字/秒），避免配音超时。「分镜师」将文案拆分为分镜表，并做严格校验：分镜 JSON 结构硬校验、镜头数与时长约束、每个镜头绑定一张参考图（同一张图可复用到多个镜头，展现同一地点的不同特点）；随后将 VLM 视觉档案落成逐镜头的画面约束（锚定地标、不锁死构图），保证分镜与真实景点一致。")

heading(doc, "3.6 音色与配乐", 2)
body(doc, "提供 8 种预设音色（男女声、纪录片 / 治愈 / 活力等风格）与 15 首免费商用 BGM，均支持在线试听；也可用 Seedance 生成自定义音色、或上传用户自己的录音作为参考音色。系统另提供「AI 选曲方向」建议，结合方案、旁白与分镜给出音乐风格、节奏、情绪与检索关键词。")

heading(doc, "3.7 逐镜头视频生成与合成", 2)
body(doc, "将「参考图 + 参考音色 + 本段旁白 + 时间线」编译为每个镜头的生成输入，调用 Seedance 逐镜头生成原生音视频（提交间留间隔、限流退避、失败自动重试一次）。超 15 秒的长镜头自动拆分为「续写片段」，以前一片段视频作为后续输入的起点，保证同一条镜头连贯。最后用 FFmpeg 将各镜头归一化、拼接，并按响度标准（-23 LUFS）混入 BGM，产出「无配乐纯净版」与「带配乐版」两个成片版本，支持后续混音调节。")

# ============ 四、Agent 模式与 RAG ============
heading(doc, "四、重点二：Agent 模式与 RAG", 1)

heading(doc, "4.1 Agent 模式：从「填表」到「对话式创作」", 2)
body(doc, "系统提供两条创作路径：传统工作台（分步表单）与 Agent 对话（全程陪伴）。Agent 不是简单的槽位填充，而是基于 ReAct（思考—行动—观察）循环的真 Agent：模型自主判断该调用哪个工具、该追问什么，通过工具调用与后端确定性逻辑协作。")
body(doc, "Agent 工具面覆盖两个阶段：")
bullet(doc, "创建阶段（阶段①）：kb_search（查知识库）、ask_user（必填信息缺失时才追问）、complete_brief（提交创作参数）。字段契约只写在工具的参数 Schema 里，模型据此自行决策，这是「真 Agent」与「槽位填充」的分界。")
bullet(doc, "项目阶段（编排者）：read_state（读状态或任意一张卡）、edit_plan / edit_copywriting / edit_storyboard / edit_media（按指令修改卡片）、rollback_to（回退到指定阶段，下游作废）、advance（推进下一步）。")
body(doc, "Agent 的关键设计有四点：")
num(doc, "事件流式交互：思考过程、工具调用、工具结果、回复增量均通过 SSE 实时推送给前端，用户能看到 Agent 的每一步「思考与行动」。")
num(doc, "可编辑卡片：文案、分镜、骨架、选图等均渲染为可编辑卡片，Agent 改卡即「应用 + 重新出卡」，用户确认或用对话继续推进，两条路径语义一致。")
num(doc, "上下文成本控制：每轮只注入项目「状态摘要」，模型要看/改某张卡全文时用 read_state 按需取，避免把整条会话与全部分镜塞进上下文。")
num(doc, "授权闸门：生成镜头、合成成片是「花钱且耗时」的动作，没有用户明确的推进意图（继续 / 确认 / 开始生成等）绝不擅自执行，先提议并请用户确认。")

heading(doc, "4.2 RAG 三层检索增强", 2)
body(doc, "系统在「文本」与「图片」两个维度都实现了检索增强，保证生成内容既基于事实、又贴合真实景点画面：")
bullet(doc, "文本知识库 RAG：浙江文旅知识库（16 处地标，含事实条目、地标、搜索标签、授权图片与来源）按地点/城市/主题检索，命中结果注入文案 Prompt，约束「只写有事实依据的内容，禁止编造具体数据与典故」。")
bullet(doc, "图片素材库 RAG（多模态向量检索）：素材库图片经 VLM 自动打标后，同时建立「文本向量」（描述/标签/地点）与「画面向量」（多模态模型直接编码图片内容）。召回时按镜头画面内容查询，融合分 = 0.65 × 画面向量余弦 + 0.35 × 文本向量余弦，再叠加「地点过滤」与「相关性阈值」，宁缺毋滥、绝不凑数。")
bullet(doc, "参考图视觉 RAG（Visual RAG）：把用户确认的实景图经 VLM 观察后构建「景点视觉档案」，将可辨识稳定特征、可自由设计项、不可靠视角等视觉事实注入文案与分镜 Prompt，实现「图像 → 文本 → 视频」的证据链落地。")
body(doc, "RAG 实现了完整闭环：素材「入库打标 → 建立索引 → 查询召回 → 注入生成」；且用户从搜索中确认的实景图会自动归档进素材库并补齐向量，让知识库越用越丰富、召回越用越准。embedding 服务不可用时自动降级为关键词匹配，保证离线也能自检与运行。")

# ============ 五、其他创新点 ============
heading(doc, "五、重点三：其他创新点", 1)

heading(doc, "5.1 视觉档案 Grounding：防幻觉的「真景生成」", 2)
body(doc, "传统文生视频容易「张冠李戴」。本系统以「实景参考图 + VLM 视觉观察 + 视觉档案约束」形成证据链：分镜与生成提示词明确要求参考图「只负责确认地点与主体身份，不是构图模板」，把地标稳定特征列为锚点（must_keep）、把运镜/天气/人物动作等列为可自由创作（allowed_changes），并列出不可靠视角（unsupported_shots）禁止生成，从而在「像真实景点」与「有创作自由度」之间取得平衡，避免成片变成「照片轻微动起来」。")

heading(doc, "5.2 全片音色一致性", 2)
body(doc, "为保证成片听起来是「同一个解说人」，系统为全片注入统一参考音色，并在提示词中明确「只参考说话人的声音身份（音色、年龄感、咬字习惯、口音）」，每段按当前内容自然朗读；同时用参考音频的 SHA256 做版本校验，音色一旦变更即作废旧镜头，避免新旧声音混剪。")

heading(doc, "5.3 版权合规与内容安全体系", 2)
body(doc, "系统内置三层合规机制：内容安全（Prompt 明确禁止生成 BGM 混入、字幕水印、名人声线、未成年人等）；版权合规（知识库使用 Unsplash License、曲库使用 Mixkit 免费商用授权，搜索结果保留来源页面、发布前标注需人工复核，不自动授予商用许可）；安全防护（参考图下载带 SSRF 防护，仅允许公网可达地址，重定向逐跳校验）。")

heading(doc, "5.4 工程健壮性", 2)
body(doc, "围绕真实落地的可靠性做了大量工程化设计：状态与任务全程落盘，进程崩溃后可从 interrupted_stage 恢复续作；视频提交串行化 + 限流退避，避免并发超额；多 Key 自动切换；同一项目同一阶段单飞防并发覆盖；失败镜头可单独重试；长镜头续写；成片双版本与混音调节。")

heading(doc, "5.5 无 Key 可演示的 demo 模式", 2)
body(doc, "在没有配置任何模型 Key 的环境下，系统可回放真实成果数据走完全流程，保证评审现场即使网络受限也能完整演示，降低演示风险。")

# ============ 六、评分标准对照 ============
heading(doc, "六、与评分标准的对照", 1)
body(doc, "本系统的能力与赛题评分维度一一对应：", space_after=4)
bullet(doc, "场景完整性与应用价值（25%）：覆盖 6 类文旅场景，围绕浙江城市/景区/节庆/非遗完整落地，符合文旅传播真实需求。")
bullet(doc, "AIGC 生成效果（30%）：文案、配音、音乐、视频端到端生成，实景参考 + 视觉档案保证画面真实性与风格一致性。")
bullet(doc, "技术方案与创新性（25%）：多智能体编排、图片 RAG（多模态向量 + 双向量融合）、视觉档案 Grounding、音色一致性、授权闸门等多项技术创新。")
bullet(doc, "系统体验与作品完整度（20%）：双入口（工作台 + Agent）、全程可编辑预览、成片导出、项目报告与演示材料完整。")

# ============ 七、结语 ============
heading(doc, "七、结语", 1)
body(doc, "TravelGen 以「真实、可控、可用」为核心设计理念，通过「实景参考 + 视觉 RAG + 多智能体编排」把 AIGC 的多模态能力收敛到浙江文旅传播这一垂直场景，既解决了传统文旅视频成本高、周期长、个性化不足的痛点，又在生成质量、版权合规与工程可靠性上达到可落地、可演示、可推广的水平。")

out = r"D:\code\TravelGen-main\TravelGen_文字稿梳理.docx"
doc.save(out)
print("saved:", out)
