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

// 从分镜/音色阶段退回方案确认（只回退状态，重新确认方案后才会重做镜头）。
// allowFailed 只给工作台「流程执行失败」页用；agent 的「返回修改文案」不传该参数，
// 状态守卫与以前完全一致。
export function reopenPlan(pid, { allowFailed = false } = {}) {
  return request(`/api/projects/${pid}/plan/reopen`, {
    method: 'POST',
    ...(allowFailed ? { body: JSON.stringify({ allow_failed: true }) } : {}),
  })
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

// 给单个镜头换参考图：从平台图片素材库里选一张（后端复制成项目参考图并做 VLM 分析）
export function setShotReferenceFromLibrary(pid, shotId, imageId) {
  return request(`/api/projects/${pid}/shots/${shotId}/reference-from-library`, {
    method: 'POST',
    body: JSON.stringify({ image_id: imageId }),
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

// ── Agent 对话（SSE 流式） ──
// 三个阶段的接口共用同一个事件流读取器；onEvent 逐条接收事件对象。
async function streamSSE(path, payload, { onEvent, signal } = {}) {
  const token = getToken()
  const res = await fetch(`${API_BASE}${path}`, {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json',
      ...(token ? { Authorization: `Bearer ${token}` } : {}),
    },
    body: JSON.stringify(payload),
    signal,
  })
  if (!res.ok) {
    let data = null
    try { data = await res.json() } catch { /* ignore */ }
    const err = new Error(data?.detail?.message || `请求失败 (${res.status})`)
    err.status = res.status
    err.code = data?.detail?.code
    throw err
  }
  if (!res.body) throw new Error('当前浏览器不支持流式响应')
  const reader = res.body.getReader()
  const decoder = new TextDecoder()
  let buffer = ''
  for (;;) {
    const { done, value } = await reader.read()
    if (done) break
    buffer += decoder.decode(value, { stream: true })
    let idx
    while ((idx = buffer.indexOf('\n\n')) !== -1) {
      const raw = buffer.slice(0, idx).trim()
      buffer = buffer.slice(idx + 2)
      if (!raw.startsWith('data:')) continue
      const data = raw.slice(5).trim()
      if (data === '[DONE]') return
      try { onEvent?.(JSON.parse(data)) } catch { /* 忽略坏行 */ }
    }
  }
}

// 阶段①：自然语言需求 → 创作参数
export function streamAgentBrief(payload, opts) {
  return streamSSE('/api/agent/brief', payload, opts)
}

// 统一编排入口：项目模式下（step>=2）任意阶段的自然语言对话（回答/改卡/回退/推进）
export function streamAgentChat(payload, opts) {
  return streamSSE('/api/agent/chat', payload, opts)
}

// 阶段②：生成内容骨架（大纲 / 镜头需求 / 风格卡）
export function streamAgentPlan(pid, payload = {}, opts) {
  return streamSSE(`/api/projects/${pid}/agent/plan`, payload, opts)
}

// 阶段②-确认：应用骨架修改 → 检索实景图 → 输出选图卡
export function streamAgentPlanConfirm(pid, patch, opts) {
  return streamSSE(`/api/projects/${pid}/agent/plan/confirm`, patch, opts)
}

// 阶段③：骨架 → 检索实景图 → 输出按镜头分组的选图卡
export function streamAgentReferences(pid, payload = {}, opts) {
  return streamSSE(`/api/projects/${pid}/agent/references`, payload, opts)
}

// 阶段③-重新检索：补搜缺图镜头 / 换一批，只更新选图卡、不推进阶段
export function streamAgentReferenceSearch(pid, payload = {}, opts) {
  return streamSSE(`/api/projects/${pid}/agent/references/search`, payload, opts)
}

// 阶段③-确认：分析参考图并生成文案
export function streamAgentReferenceConfirm(pid, selection, opts) {
  return streamSSE(`/api/projects/${pid}/agent/references/confirm`, { selection }, opts)
}

// 阶段④：读取文案（幂等，供刷新恢复）
export function streamAgentCopywriting(pid, payload = {}, opts) {
  return streamSSE(`/api/projects/${pid}/agent/copywriting`, payload, opts)
}

// 阶段④-确认：应用文案 → 生成分镜 → 输出分镜卡
export function streamAgentCopywritingConfirm(pid, text, opts) {
  return streamSSE(`/api/projects/${pid}/agent/copywriting/confirm`, { text }, opts)
}

// 阶段⑤-确认：应用分镜修改 → 输出音色/配乐卡
export function streamAgentStoryboardConfirm(pid, shots, opts) {
  return streamSSE(`/api/projects/${pid}/agent/storyboard/confirm`, { shots }, opts)
}

// 阶段⑥：音色/配乐卡数据（幂等）。刷新页面、上传音色后重新拉取预设/音色库/候选。
export function getAgentMedia(pid) {
  return request(`/api/projects/${pid}/agent/media`)
}

// 阶段⑥：只轮询自定义音色候选（生成样本时每 2.5s 调用，比整张卡轻）。
export function getAgentVoiceCandidates(pid) {
  return request(`/api/projects/${pid}/agent/voice-candidates`)
}

// 阶段⑥-确认：应用音色/BGM → 生成全部镜头（轮询）→ video_ready
export function streamAgentMediaConfirm(pid, payload, opts) {
  return streamSSE(`/api/projects/${pid}/agent/media/confirm`, payload, opts)
}

// 阶段⑦：合成成片 → 输出成片卡
export function streamAgentRender(pid, opts) {
  return streamSSE(`/api/projects/${pid}/agent/render`, {}, opts)
}

// ── Agent 会话历史（服务端落库，供侧边栏罗列与回看） ──
// 会话 id 由前端生成（s_ 前缀），PUT 幂等 upsert；data 是 messages+draft+step+picked_model 快照。
export function saveAgentSession(sid, { title, status, project_id, data }) {
  return request(`/api/agent/sessions/${sid}`, {
    method: 'PUT',
    body: JSON.stringify({ title, status, project_id, data }),
  })
}
export function listAgentSessions() {
  return request('/api/agent/sessions')
}
export function getAgentSession(sid) {
  return request(`/api/agent/sessions/${sid}`)
}
// 手动重命名：后端会记 title_locked，之后自动同步不会把名字改回去
export function renameAgentSession(sid, title) {
  return request(`/api/agent/sessions/${sid}`, {
    method: 'PATCH',
    body: JSON.stringify({ title }),
  })
}
export function deleteAgentSession(sid) {
  return request(`/api/agent/sessions/${sid}`, { method: 'DELETE' })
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

// ── 图片素材库（manual 个人上传 / partner 机构图库接入 / qianfan 千帆选中 / system 系统预置）──
export function getLibraryImages({ source, q } = {}) {
  const params = new URLSearchParams()
  if (source && source !== 'all') params.set('source', source)
  if (q) params.set('q', q)
  const qs = params.toString()
  return request(`/api/library/images${qs ? `?${qs}` : ''}`)
}

// 第一档：手动上传（支持多张，零输入；名称取文件名，地点/描述/标签由 VLM 自动生成）
export function uploadLibraryImages(files) {
  const body = new FormData()
  for (const file of files) body.append('files', file)
  return request('/api/library/images', {
    method: 'POST',
    body,
    signal: AbortSignal.timeout(300000),
  })
}

// 第二档：机构图库接入——传整个文件夹；paths 为相对路径，第一层目录名即景点名
export function importLibraryImages(files, paths = []) {
  const body = new FormData()
  for (const file of files) body.append('files', file)
  for (const p of paths) body.append('paths', p)
  return request('/api/library/images/import', {
    method: 'POST',
    body,
    signal: AbortSignal.timeout(600000),
  })
}

// 修改描述 / 地点（VLM 认错景点时手动纠正；后端会重算语义向量）
export const updateLibraryImage = (iid, patch) => request(`/api/library/images/${iid}`, { method: 'PATCH', body: JSON.stringify(patch) })
// 重新跑 RAG 打标：打标中断/失败时自愈
export const retagLibraryImage = (iid) => request(`/api/library/images/${iid}/retag`, { method: 'POST' })
export const deleteLibraryImage = (iid) => request(`/api/library/images/${iid}`, { method: 'DELETE' })
// 批量删除：系统预置图（全平台共享）删不掉，会在 skipped 里回传，前端据此提示
export async function deleteLibraryImages(ids) {
  try {
    return await request('/api/library/images/batch-delete', { method: 'POST', body: JSON.stringify({ ids }) })
  } catch (e) {
    // 老后端没有这个路由时返回 404，直接提示重启，否则用户只会看到「请求失败 (404)」
    throw e.status === 404 ? new Error('批量删除接口不可用，请重启后端服务后再试') : e
  }
}

// 把响应体存成文件：图片库单张 / 批量下载共用一套逻辑
function saveBlob(blob, name) {
  const url = URL.createObjectURL(blob)
  const link = document.createElement('a')
  link.href = url
  link.download = name
  link.click()
  setTimeout(() => URL.revokeObjectURL(url), 60000)
}

export async function downloadLibraryImage(iid, name) {
  const res = await fetch(`${API_BASE}/api/library/images/${iid}/download`, { headers: { Authorization: `Bearer ${getToken()}` } })
  if (!res.ok) throw new Error(res.status === 401 ? '登录已失效，请重新登录' : '下载失败，文件可能已不存在')
  saveBlob(await res.blob(), name)
}

// 批量下载：后端把多张图打成一个 zip —— 浏览器不允许一次点击连续触发多个下载
export async function downloadLibraryImagesArchive(ids, name = '素材库图片.zip') {
  const res = await fetch(`${API_BASE}/api/library/images/archive`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', Authorization: `Bearer ${getToken()}` },
    body: JSON.stringify({ ids }),
    signal: AbortSignal.timeout(180000), // 几十张图打包 + 传输，留足时间
  })
  if (!res.ok) {
    throw new Error(res.status === 401
      ? '登录已失效，请重新登录'
      : res.status === 404 ? '没有可打包的图片文件，或后端服务未更新（请重启后端）' : '批量下载失败，请稍后重试')
  }
  saveBlob(await res.blob(), name)
}
