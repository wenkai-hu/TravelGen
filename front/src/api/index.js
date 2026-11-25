// 后端 API 封装 —— V1 分阶段契约（/api/*），与 backend/v1_router.py 一一对应
// 开发时走 vite 代理（vite.config.js → http://127.0.0.1:8000）；
// 独立部署时在 .env 里填 VITE_API_BASE。
import { getToken } from "../auth";

const API_BASE = (import.meta.env.VITE_API_BASE || '').replace(/\/$/, '')

async function request(path, options = {}) {
  let res
  // 登录态自动带 Authorization；未登录（如 /api/auth/login）则不发
  const token = getToken()
  // FormData 不能手动设 Content-Type —— multipart 的 boundary 要由浏览器生成
  const isForm = typeof FormData !== 'undefined' && options.body instanceof FormData
  const headers = {
    ...(isForm ? {} : { 'Content-Type': 'application/json' }),
    ...(token ? { Authorization: `Bearer ${token}` } : {}),
    ...options.headers,
  }
  try {
    // 20s 超时兜底：后端请求挂起时不能永久阻塞调用方（转圈按钮 / 轮询调用方会被挂死）
    res = await fetch(`${API_BASE}${path}`, {
      headers,
      ...options,
      signal: options.signal ?? AbortSignal.timeout(20000),
    })
  } catch (e) {
    if (e?.name === 'AbortError') {
      const err = new Error('请求超时（20s），请检查后端服务是否运行')
      err.status = 0
      throw err
    }
    throw e
  }
  let data = null
  try {
    data = await res.json()
  } catch {
    /* 空响应体 */
  }
  if (!res.ok) {
    // 后端统一错误结构 { detail: { code, message, detail } }
    const err = new Error(data?.detail?.message || `请求失败 (${res.status})`)
    err.code = data?.detail?.code
    err.status = res.status
    throw err
  }
  return data
}

// 接口1：创建项目（POST /api/projects，202）→ { project_id, status, ... }
export function createProject(payload) {
  return request('/api/projects', { method: 'POST', body: JSON.stringify(payload) })
}

// 轮询入口：项目全量状态（GET /api/projects/{pid}）
export function getProject(pid) {
  return request(`/api/projects/${pid}`)
}

// 接口1.1：查询联网搜图 / VLM 分析阶段状态与候选图片
export function getProjectReferences(pid) {
  return request(`/api/projects/${pid}/references`)
}

// 内容骨架：看核心字段（outline/shots/style），改完由后端自动对齐其余字段
export function getPlanBrief(pid) {
  return request(`/api/projects/${pid}/plan/brief`)
}

export function updatePlanBrief(pid, payload) {
  return request(`/api/projects/${pid}/plan/brief`, {
    method: 'PUT',
    body: JSON.stringify(payload),
  })
}

// 接口1.3：添加一张用户自己的参考图 —— 传文件，或给一个远端链接，可指定属于哪个镜头。
export function addReferenceSource(pid, { file, url, shotIndex } = {}) {
  const body = new FormData()
  if (file) body.append('file', file)
  if (url) body.append('url', url)
  if (shotIndex != null) body.append('shot_index', String(shotIndex))
  return request(`/api/projects/${pid}/reference-uploads`, {
    method: 'POST',
    body,
    // 传文件比 JSON 调用慢得多，20s 默认超时不够用
    signal: AbortSignal.timeout(120000),
  })
}

// 接口1.2：用户确认参考图（按镜头勾选），后端随后下载并调用 VLM
export function confirmProjectReferences(pid, shotReferences) {
  return request(`/api/projects/${pid}/references/confirm`, {
    method: 'POST',
    body: JSON.stringify({ shot_references: shotReferences, auto_order: false }),
  })
}

// 接口2：确认/修改方案（PUT /api/projects/{pid}/plan）→ 返回 { plan_id, ... }
export function confirmPlan(pid, copywriting) {
  return request(`/api/projects/${pid}/plan`, {
    method: 'PUT',
    body: JSON.stringify({ copywriting }),
  })
}

// 从分镜/音色阶段退回方案确认（只回退状态，重新确认方案后才会重做镜头）
export function reopenPlan(pid) {
  return request(`/api/projects/${pid}/plan/reopen`, { method: 'POST' })
}

// 接口3：生成分镜（POST /api/projects/{pid}/storyboard，202），plan_id 防并发覆盖
export function createStoryboard(pid, planId, replan = false) {
  return request(`/api/projects/${pid}/storyboard`, {
    method: 'POST',
    body: JSON.stringify({ plan_id: planId ?? null, replan }),
  })
}

// 接口2.1：快速生成分镜（仅视频模式，跳过旁白文案与配音）
export function createQuickStoryboard(pid) {
  return request(`/api/projects/${pid}/quick-storyboard`, { method: 'POST' })
}

// Seedance 参考音色与后期 BGM 素材。
export function getVoicePresets() {
  return request('/api/voice-presets')
}

export function getBgmCatalog() {
  return request('/api/bgm')
}

export function createVoiceCandidate(pid, description) {
  return request(`/api/projects/${pid}/voice-candidates`, {
    method: 'POST',
    body: JSON.stringify({ description }),
  })
}

// 上传用户自己的参考音色（mp3 / wav / m4a…），后端转码后直接进入「我的音色库」。
export function uploadVoice(pid, { file, name, description } = {}) {
  const body = new FormData()
  if (file) body.append('file', file)
  if (name) body.append('name', name)
  if (description) body.append('description', description)
  return request(`/api/projects/${pid}/voice-uploads`, {
    method: 'POST',
    body,
    // 转码 + 归档比 JSON 调用慢，20s 默认超时不够用
    signal: AbortSignal.timeout(120000),
  })
}

export function selectVoice(pid, payload) {
  return request(`/api/projects/${pid}/voice`, {
    method: 'PUT',
    body: JSON.stringify(payload),
  })
}

export function refreshBgmRecommendations(pid) {
  return request(`/api/projects/${pid}/bgm/recommendations`, { method: 'POST' })
}

export function selectBgm(pid, payload) {
  return request(`/api/projects/${pid}/bgm`, {
    method: 'PUT',
    body: JSON.stringify(payload),
  })
}

export function mixRender(pid, payload) {
  return request(`/api/projects/${pid}/render/mix`, {
    method: 'POST',
    body: JSON.stringify(payload),
  })
}

// 接口4：修改单个镜头（PUT /api/projects/{pid}/shots/{shot_id}），只传要改的字段
export function updateShot(pid, shotId, patch) {
  return request(`/api/projects/${pid}/shots/${shotId}`, {
    method: 'PUT',
    body: JSON.stringify(patch),
  })
}

// 给单个镜头换参考图：上传新图，后端落盘并做 VLM 分析（图片含真人被平台拦截时使用）
export function uploadShotReference(pid, shotId, file) {
  const body = new FormData()
  body.append('file', file)
  return request(`/api/projects/${pid}/shots/${shotId}/reference-upload`, {
    method: 'POST',
    body,
    signal: AbortSignal.timeout(180000),
  })
}

// 新管线：一个 Segment 可包含多个 Shot，一次 Seedance 请求生成整段。
export function generateSegments(pid, segmentIds) {
  return request(`/api/projects/${pid}/generate`, {
    method: 'POST',
    body: JSON.stringify({ segments: segmentIds, generate_video: true }),
  })
}

export function generateShots(pid, shotIds) {
  return request(`/api/projects/${pid}/generate`, {
    method: 'POST',
    body: JSON.stringify({ shot_ids: shotIds, generate_video: true }),
  })
}

export function updateSegment(pid, segmentId, patch) {
  return request(`/api/projects/${pid}/segments/${segmentId}`, {
    method: 'PUT',
    body: JSON.stringify(patch),
  })
}

export function regenerateSegment(pid, segmentId, payload = {}) {
  return request(`/api/projects/${pid}/segments/${segmentId}/regenerate`, {
    method: 'POST',
    body: JSON.stringify(payload),
  })
}

export function createRender(pid, payload = {}) {
  return request(`/api/projects/${pid}/render`, {
    method: 'POST',
    body: JSON.stringify(payload),
  })
}

export function getRenderStatus(pid) {
  return request(`/api/projects/${pid}/render/status`)
}

// 单镜头重生成（POST /api/projects/{pid}/shots/{shot_id}/regenerate，202）
export function regenerateShot(pid, shotId, payload) {
  return request(`/api/projects/${pid}/shots/${shotId}/regenerate`, {
    method: 'POST',
    body: JSON.stringify(payload),
  })
}

// 知识库检索（GET /api/kb/search?q=&top_k=），供知识点预览
export function searchKb(q, topK = 5) {
  return request(`/api/kb/search?q=${encodeURIComponent(q)}&top_k=${topK}`)
}

// 登录注册（/api/auth/*，后端 backend/app/api/routes/auth.py）
// 注册策略：生产环境要求邀请码，本地调试可关闭（由后端 /api/auth/registration-policy 返回）
export async function getAuthPolicy() {
  try {
    return await request('/api/auth/registration-policy')
  } catch {
    // 取不到策略时按「需要邀请码」处理（安全默认）
    return { require_invite: true, rate_limit: true }
  }
}
export function register(payload) {
  return request('/api/auth/register', { method: 'POST', body: JSON.stringify(payload) })
}
export function login(payload) {
  return request('/api/auth/login', { method: 'POST', body: JSON.stringify(payload) })
}

// 历史记录：我的项目列表（GET /api/projects，仅返回当前用户的项目）
export function listProjects() {
  return request('/api/projects')
}

export const createProjectDraft = (payload) => request('/api/project-drafts', { method: 'POST', body: JSON.stringify({ request: payload }) })
export const saveProjectDraft = (pid, section, data, options = {}) => request(`/api/projects/${pid}/draft`, { method: 'PATCH', body: JSON.stringify({ section, data }), ...options })
export const startProjectDraft = (pid, payload) => request(`/api/projects/${pid}/start`, { method: 'POST', body: JSON.stringify(payload) })
export const renameProject = (pid, name) => request(`/api/projects/${pid}`, { method: 'PATCH', body: JSON.stringify({ name }) })
export const deleteProject = (pid) => request(`/api/projects/${pid}`, { method: 'DELETE' })
export const retryProject = (pid) => request(`/api/projects/${pid}/retry`, { method: 'POST' })
export const getLibraryVideos = () => request('/api/library/videos')
export const getLibraryVoices = () => request('/api/library/voices')
export const renameLibraryVoice = (vid, name) => request(`/api/library/voices/${vid}`, { method: 'PATCH', body: JSON.stringify({ name }) })
export const deleteLibraryVoice = (vid) => request(`/api/library/voices/${vid}`, { method: 'DELETE' })
export async function downloadLibraryAsset(assetId, name) {
  const res = await fetch(`${API_BASE}/api/library/assets/${assetId}/download`, { headers: { Authorization: `Bearer ${getToken()}` } })
  if (!res.ok) throw new Error(res.status === 401 ? '登录已失效，请重新登录' : '下载失败，文件可能已不存在')
  const url = URL.createObjectURL(await res.blob())
  const link = document.createElement('a')
  link.href = url
  link.download = name
  link.click()
  setTimeout(() => URL.revokeObjectURL(url), 60000)
}
