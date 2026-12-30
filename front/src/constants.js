import {
  PhBuildings,
  PhConfetti,
  PhMapPin,
  PhMountains,
  PhNeedle,
  PhSparkle,
} from '@phosphor-icons/vue'

// 与后端 backend/constants.py 保持一致的前端枚举（改后端时记得同步这里）
// 场景类型：首页卡片选择器的数据源（6 类，覆盖比赛要求 ≥2 类）
// icon 是 Phosphor 组件（全站统一图标家族），渲染时用 <component :is="s.icon" />
export const SCENE_TYPES = [
  { value: '城市形象宣传', icon: PhBuildings, desc: '航拍地标，城市气质' },
  { value: '景区推荐', icon: PhMountains, desc: '核心景观与特色体验' },
  { value: '节庆活动推广', icon: PhConfetti, desc: '节庆氛围与行动召唤' },
  { value: '非遗文化传播', icon: PhNeedle, desc: '传统技艺的年轻表达' },
  { value: '打卡视频', icon: PhMapPin, desc: '年轻人爱分享的机位' },
  { value: '其他', icon: PhSparkle, desc: '自由主题创作' },
]

export const ASPECT_RATIOS = ['9:16', '16:9', '1:1']
// 只对外提供 720p / 1080p 两档（480p 已下线：对成片画质没有意义）
export const RESOLUTIONS = ['720p', '1080p']
// 视频模型档位
export const VIDEO_MODELS = ['seedance-2.5', 'seedance-2.0', 'h3']
// 分辨率选项：三个档位统一给 720p / 1080p 两档。
// 注意 2.0-fast 与自建 MiniMax H3 实际最高只到 720p —— 后端建项目时会把 1080p
// 自动收敛到 720p 并在项目提示里说明（见 workflow._align_video_resolution），
// 所以界面上不再按模型裁剪选项，避免出现「选了某个模型就没有 1080p」的情况。
export const VIDEO_MODEL_RESOLUTIONS = {
  'seedance-2.5': ['720p', '1080p'],
  'seedance-2.0': ['720p', '1080p'],
  'h3': ['720p', '1080p'],
}
export function resolutionsForModel(videoModel) {
  return VIDEO_MODEL_RESOLUTIONS[videoModel] || RESOLUTIONS
}
export function videoModelLabel(m) {
  return m === 'h3' ? 'MiniMax H3' : `Seedance ${m.replace('seedance-', '')}`
}

// 时长：与后端 schemas.py Field(60, ge=15, le=120) 对齐
export const DURATION_RANGE = { min: 15, max: 120, default: 60 }

export const DEFAULT_AUDIENCE = '18-35岁年轻游客'
export const DEFAULT_STYLE = '大气唯美'

// 人群 / 风格预设：首页工作台与 Agent 参数卡共用（两处都要能选，也要能自定义）
export const AUDIENCE_PRESETS = [
  '18-35岁年轻游客',
  '亲子家庭',
  '银发康养游客',
  '商务差旅',
  '学生党',
]
export const STYLE_PRESETS = [
  '大气唯美',
  '国风古韵',
  '青春活力',
  '文艺清新',
  '水墨诗意',
  '赛博未来',
]

// 配音语种：language 原样注入旁白文案与 Seedance 提示词，预设之外支持自定义任意语种
export const DEFAULT_LANGUAGE = '中文'
export const VOICE_LANGUAGES = ['中文', '英语', '日语', '韩语', '法语', '德语', '西班牙语', '泰语', '俄语']
