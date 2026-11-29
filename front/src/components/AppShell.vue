<script setup>
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { useDialog, useMessage } from 'naive-ui'
import {
  PhSparkle, PhFolderOpen, PhSquaresFour, PhRobot,
  PhSidebarSimple, PhUser, PhSignOut, PhSignIn, PhChatText, PhPlus,
  PhDotsThree, PhPencilSimple, PhTrash,
} from '@phosphor-icons/vue'
import ThemeToggle from './ThemeToggle.vue'
import SiteFooter from './SiteFooter.vue'
import logoUrl from '../images/logo.png'
import { getUsername, isLoggedIn, logout } from '../auth'
import {
  resetSession as resetAgentSession,
  sessionId as currentSessionId,
} from '../stores/agentSession'
import { deleteAgentSession, listAgentSessions, renameAgentSession } from '../api'

const route = useRoute()
const router = useRouter()
const message = useMessage()
const dialog = useDialog()
const collapsed = ref(false)
const loggedIn = ref(isLoggedIn())
const username = ref(getUsername() || '')
const isLogin = computed(() => route.name === 'login')
// Agent 页是「整屏对话」形态：页脚不显示，整页固定一屏，只让消息区自己滚（避免出现两条滚动条）
// 会话历史回看用的是同一个对话组件，排版也必须是整屏对话形态。
const isChat = computed(
  () => route.name === 'agent' || route.name === 'session-detail',
)
const activePage = computed(() => {
  if (route.name === 'projects' || route.name === 'library') {
    return route.name
  }
  // 历史会话属于 Agent 模式，导航高亮跟着 Agent 走
  return route.name === 'agent' || route.name === 'session-detail' ? 'agent' : 'home'
})

// 当前会话行：和导航高亮必须同源，只有真的在 Agent 里才亮。
// 会话是挂在 Agent 下面的，所以「某条会话选中」和「Agent 选中」永远成对出现；
// 工作台 / 项目 / 素材 不属于 Agent —— 那里一条会话都不该亮
//（store 里的 sessionId 会跨页保留，用来接着聊，不能拿它当「页面位置」）。
const activeSessionId = computed(() => {
  if (route.name === 'session-detail') return String(route.params.id || '')
  // /agent 但 store 里还挂着某条会话（正在聊）：这一行和导航的 Agent 一起亮
  if (route.name === 'agent') return String(currentSessionId.value || '')
  return ''
})
const links = [
  { id: 'home', to: '/', label: '工作台', icon: PhSparkle },
  { id: 'agent', to: '/agent', label: 'Agent', icon: PhRobot },
  { id: 'projects', to: '/projects', label: '项目', icon: PhFolderOpen },
  { id: 'library', to: '/library', label: '素材', icon: PhSquaresFour },
]

// ── 会话历史（素材按钮下方罗列） ──
// 只读入口：点开会话回看整个 agent 流程；项目/素材库的打开逻辑保持不变。
const sessions = ref([])
let sessionTimer = null

function relative(iso) {
  const t = new Date(iso).getTime()
  if (!t) return ''
  const diff = Date.now() - t
  const m = Math.floor(diff / 60000)
  if (m < 1) return '刚刚'
  if (m < 60) return `${m} 分钟前`
  const h = Math.floor(m / 60)
  if (h < 24) return `${h} 小时前`
  const d = Math.floor(h / 24)
  if (d < 7) return `${d} 天前`
  return new Date(iso).toLocaleDateString('zh-CN', { month: 'numeric', day: 'numeric' })
}

async function loadSessions() {
  if (!isLoggedIn()) {
    sessions.value = []
    return
  }
  try {
    const rows = (await listAgentSessions()).sessions || []
    // 「+ 新会话」只是一次新建，没说话之前不该算历史。新版本后端已经不返回这种
    // 空壳记录；这里再兜一层，后端没重启（旧版本还在把「新会话」空壳列出来）时
    // 侧边栏也不会多出一条点开是空的「新会话」。
    // 只过滤「能确定是空壳」的行（0 条消息、没进项目模式、没预览），
    // 字段缺失（更旧的后端）时照常显示，避免把真会话也误伤掉。
    sessions.value = rows.filter((s) => {
      if (s.message_count === undefined || s.message_count === null) return true
      const blank = !Number(s.message_count) && !s.project_id && !String(s.preview || '').trim()
      return !blank
    })
  } catch {
    // 会话列表是增强入口：后端旧版本/断网时静默，不影响主功能
  }
}

/* ── 行内操作菜单（重命名 / 删除，形态对齐 DSH 工作区菜单） ── */
const menuId = ref('')
const menuPos = ref({ top: 0, left: 0 })
const menuEl = ref(null)
const MENU_WIDTH = 148
const MENU_HEIGHT = 92

// 菜单挂在 body（Teleport）：侧边栏是滚动容器，绝对定位会被裁掉一半。
function openMenu(session, event) {
  if (menuId.value === session.id) {
    menuId.value = ''
    return
  }
  const rect = event.currentTarget.getBoundingClientRect()
  const left = Math.max(
    8,
    Math.min(rect.right - MENU_WIDTH, window.innerWidth - MENU_WIDTH - 8),
  )
  // 靠近视口底部时向上翻，避免菜单被切掉
  const below = rect.bottom + 6
  const top = below + MENU_HEIGHT > window.innerHeight - 8
    ? Math.max(8, rect.top - MENU_HEIGHT - 6)
    : below
  menuPos.value = { top, left }
  menuId.value = session.id
}

function closeMenu() {
  menuId.value = ''
}

function onDocumentClick(event) {
  if (!menuId.value) return
  if (menuEl.value?.contains(event.target)) return
  // 点「…」按钮本身由 @click.stop 处理，不会走到这里
  menuId.value = ''
}

function onDocumentKeydown(event) {
  if (event.key !== 'Escape') return
  if (menuId.value) menuId.value = ''
  else if (renamingId.value) cancelRename()
}

/* ── 重命名（侧边栏行内编辑） ── */
const renamingId = ref('')
const renameDraft = ref('')
const renameBusy = ref(false)
let renameInputEl = null

function focusRenameInput(el) {
  renameInputEl = el
  if (!el) return
  nextTick(() => {
    el.focus()
    el.select?.()
  })
}

function startRename(session) {
  closeMenu()
  if (!session) return
  renamingId.value = session.id
  renameDraft.value = session.title
  nextTick(() => document.querySelector('.session-rename-input')?.focus())
}

function cancelRename() {
  renamingId.value = ''
  renameDraft.value = ''
}

async function commitRename() {
  const id = renamingId.value
  if (!id || renameBusy.value) return
  const target = sessions.value.find((item) => item.id === id)
  const title = renameDraft.value.trim()
  if (!target) {
    cancelRename()
    return
  }
  if (!title) {
    message.warning('会话名称不能为空')
    renameInputEl?.focus()
    return
  }
  if (title === target.title) {
    cancelRename()
    return
  }
  renameBusy.value = true
  try {
    // 后端会记 title_locked：之后继续对话时，自动同步不会把名字改回首条消息
    const updated = await renameAgentSession(id, title)
    target.title = updated.title
    target.title_locked = true
    cancelRename()
    message.success('已重命名')
    // 正开着这条会话的回看页：标题跟着改，不用刷新
    window.dispatchEvent(
      new CustomEvent('travelgen:session-renamed', {
        detail: { id, title: updated.title },
      }),
    )
  } catch (e) {
    message.error(e.message || '重命名失败')
  } finally {
    renameBusy.value = false
  }
}

/* ── 删除 ── */
async function runDelete(session) {
  try {
    await deleteAgentSession(session.id)
    sessions.value = sessions.value.filter((item) => item.id !== session.id)
    message.success('会话记录已删除')
    // 正开着这条会话的回看页：退回 Agent，避免停在已删除的记录上
    if (route.params.id === session.id) router.push('/agent')
  } catch (e) {
    message.error(e.message || '删除失败')
  }
}

function confirmDelete(session) {
  closeMenu()
  if (!session) return
  dialog.warning({
    title: '删除会话',
    content: `确定删除「${session.title}」这条会话记录吗？已生成的项目和素材不受影响。`,
    positiveText: '删除',
    negativeText: '取消',
    // 注意：naive-ui 2.45 的 dialog 会把选项里的 onPositiveClick 和内部处理器
    // 合并成数组传给 <Dialog>，触发 "onPositiveClick is not a function"。
    // 所以删除动作挂在按钮自己的 onClick 上（内部处理器仍负责关闭弹窗）。
    positiveButtonProps: {
      type: 'error',
      onClick: () => runDelete(session),
    },
  })
}

function onMenuSelect(key, session) {
  closeMenu()
  if (!session) return
  if (key === 'rename') startRename(session)
  else if (key === 'delete') confirmDelete(session)
}

// 回看页里也能改名：同一个事件双向同步，侧边栏跟着更新，不用等下一次轮询
function onSessionRenamed(event) {
  const item = sessions.value.find((s) => s.id === event.detail?.id)
  if (item) item.title = event.detail.title
}

// 「+」= 开一条新会话（不是回到当前这条的地址）。
// resetSession 在流式进行中会自己拒绝，避免把正在生成的回复打断。
function startNewSession() {
  resetAgentSession()
  router.push('/agent')
}

// 点「Agent」= 开一段新对话：有了会话历史之后，从别处回到 Agent 模式
// 不应该还挂着上一条记录（和工作台「点进去就是新创作」的逻辑一致）。
// 已经在 Agent 页时不动，避免手滑把自己的对话清掉；流式生成中 resetSession 会拒绝。
function onNavClick(link) {
  if (link.id !== 'agent') return
  if (route.name === 'agent') return
  resetAgentSession()
}

// 当前会话高亮：统一走 activeSessionId（见上），保证和导航高亮同一套判断，
// 不会再出现「工作台亮着、某条会话也亮着」这种对不上的状态。
function isCurrentSession(session) {
  return activeSessionId.value !== '' && activeSessionId.value === session.id
}

watch(() => route.fullPath, () => {
  loggedIn.value = isLoggedIn()
  username.value = getUsername() || ''
  loadSessions()
})

onMounted(() => {
  loadSessions()
  // 在 Agent 页里新存下来的会话，能在一个轮询周期内冒出来，不用等切页
  sessionTimer = setInterval(() => {
    if (!document.hidden && isLoggedIn()) loadSessions()
  }, 15000)
  document.addEventListener('click', onDocumentClick)
  document.addEventListener('keydown', onDocumentKeydown)
  window.addEventListener('travelgen:session-renamed', onSessionRenamed)
})
onBeforeUnmount(() => {
  clearInterval(sessionTimer)
  document.removeEventListener('click', onDocumentClick)
  document.removeEventListener('keydown', onDocumentKeydown)
  window.removeEventListener('travelgen:session-renamed', onSessionRenamed)
})

function onLogout() {
  logout()
  // Agent 会话挂在模块作用域里，退出登录时必须一起清掉，避免下一个人登录后看到上一个人的对话
  resetAgentSession({ force: true })
  loggedIn.value = false
  username.value = ''
  sessions.value = []
  closeMenu()
  cancelRename()
  message.success('已退出登录')
  router.push('/login')
}
</script>

<template>
  <div class="app-shell" :class="{ 'is-collapsed': collapsed, 'is-login': isLogin, 'is-chat': isChat }">
    <aside v-if="!isLogin" class="app-sidebar" aria-label="侧边栏">
      <div class="sidebar-heading">
        <router-link to="/" class="sidebar-brand" aria-label="TravelGen 工作台" title="TravelGen 工作台">
          <img :src="logoUrl" alt="" />
          <span class="sidebar-label gradient-text">TravelGen</span>
        </router-link>
        <button class="sidebar-collapse" type="button" :aria-label="collapsed ? '展开侧边栏' : '收起侧边栏'"
          :title="collapsed ? '展开侧边栏' : '收起侧边栏'" :aria-expanded="!collapsed" aria-controls="sidebar-nav" @click="collapsed = !collapsed">
          <PhSidebarSimple :size="18" />
        </button>
      </div>

      <nav id="sidebar-nav" class="sidebar-nav" aria-label="主导航">
        <router-link v-for="link in links" :key="link.id" :to="link.to" class="sidebar-link"
          :class="{ 'is-active': activePage === link.id }" :aria-current="activePage === link.id ? 'page' : undefined"
          :aria-label="link.label" :title="link.label" @click="onNavClick(link)">
          <component :is="link.icon" :size="21" :weight="activePage === link.id ? 'fill' : 'regular'" />
          <span class="sidebar-label">{{ link.label }}</span>
        </router-link>
      </nav>

      <!-- 会话历史：罗列在「素材」按钮下方，点开接着那段对话聊 -->
      <div v-if="loggedIn" class="sidebar-sessions">
        <div class="sessions-head">
          <PhChatText :size="16" class="sessions-head-icon" aria-hidden="true" />
          <span class="sidebar-label">会话历史</span>
          <button
            type="button"
            class="sessions-new"
            title="新会话"
            aria-label="新会话"
            @click="startNewSession"
          >
            <PhPlus :size="16" />
          </button>
        </div>
        <div v-if="sessions.length" class="sessions-list">
          <div
            v-for="s in sessions"
            :key="s.id"
            class="session-item"
            :class="{
              'is-active': isCurrentSession(s),
              'is-renaming': renamingId === s.id,
            }"
          >
            <!-- 行内重命名：回车/失焦保存，Esc 取消 -->
            <template v-if="renamingId === s.id">
              <input
                :ref="focusRenameInput"
                v-model="renameDraft"
                class="session-rename-input"
                maxlength="200"
                aria-label="会话名称"
                @click.stop
                @keydown.enter.prevent="commitRename"
                @keydown.esc.prevent="cancelRename"
                @blur="commitRename"
              />
            </template>
            <template v-else>
              <router-link
                :to="`/sessions/${s.id}`"
                class="session-open"
                :title="s.preview || s.title"
              >
                <span class="session-title">{{ s.title }}</span>
              </router-link>
              <span class="session-time">{{ relative(s.updated_at) }}</span>
              <button
                type="button"
                class="session-more"
                :aria-label="`会话操作：${s.title}`"
                aria-haspopup="menu"
                :aria-expanded="menuId === s.id"
                title="更多操作"
                @click.stop="openMenu(s, $event)"
              >
                <PhDotsThree :size="16" weight="bold" />
              </button>
            </template>
          </div>
        </div>
        <p v-else class="sessions-empty">暂无会话记录</p>
      </div>

      <div class="sidebar-bottom">
        <div class="sidebar-preferences">
          <span class="sidebar-label">外观模式</span>
          <ThemeToggle />
        </div>
        <div v-if="loggedIn" class="sidebar-account">
          <div class="sidebar-profile" :title="username">
            <span class="sidebar-avatar"><PhUser :size="18" /></span>
            <span class="sidebar-label sidebar-username">{{ username }}</span>
          </div>
          <button type="button" class="sidebar-logout" aria-label="退出登录" title="退出登录" @click="onLogout">
            <PhSignOut :size="19" />
          </button>
        </div>
        <router-link v-else to="/login" class="sidebar-link sidebar-login" title="登录 / 注册" aria-label="登录 / 注册">
          <PhSignIn :size="21" /><span class="sidebar-label">登录 / 注册</span>
        </router-link>
      </div>
    </aside>
    <div class="app-content">
      <div class="app-page"><slot /></div>
      <SiteFooter v-if="!isChat" />
    </div>

    <!-- 会话历史行内菜单：Teleport 到 body，避免被侧边栏滚动容器裁掉 -->
    <Teleport to="body">
      <div
        v-if="menuId"
        ref="menuEl"
        class="session-menu"
        role="menu"
        :style="{ top: `${menuPos.top}px`, left: `${menuPos.left}px` }"
        @click.stop
      >
        <button
          type="button"
          class="session-menu-item"
          role="menuitem"
          @click="onMenuSelect('rename', sessions.find((s) => s.id === menuId))"
        >
          <PhPencilSimple :size="15" />
          <span>重命名</span>
        </button>
        <button
          type="button"
          class="session-menu-item danger"
          role="menuitem"
          @click="onMenuSelect('delete', sessions.find((s) => s.id === menuId))"
        >
          <PhTrash :size="15" />
          <span>删除会话</span>
        </button>
      </div>
    </Teleport>
  </div>
</template>

<style scoped>
.app-shell {
  --sidebar-width: 232px;
  --sidebar-motion: 280ms cubic-bezier(.22, 1, .36, 1);
  min-height: 100vh;
  color: var(--color-ink);
  background: var(--color-bg);
  font-family: var(--font-sans);
}
.app-shell.is-collapsed { --sidebar-width: 76px; }
.app-content {
  min-width: 0;
  display: flex;
  flex-direction: column;
  min-height: 100vh;
  margin-left: var(--sidebar-width);
  transition: margin-left var(--sidebar-motion);
}
.app-page {
  flex: 1 0 auto;
  min-width: 0;
}
/* Agent 页：整页锁到一屏，页面本身不滚、不出第二个滚动条；输入框变成贴着底部的固定条 */
.app-shell.is-chat,
.app-shell.is-chat .app-content {
  height: 100dvh;
  min-height: 0;
}
.app-shell.is-chat .app-content { overflow: hidden; }
.app-shell.is-chat .app-page {
  flex: 1 1 auto;
  min-height: 0;
  height: 100%;
  overflow: hidden;
}
.app-sidebar {
  position: fixed;
  inset: 0 auto 0 0;
  z-index: 30;
  width: var(--sidebar-width);
  height: 100dvh;
  box-sizing: border-box;
  display: flex;
  flex-direction: column;
  padding: 24px 14px 18px;
  overflow-y: auto;
  overflow-x: hidden;
  background: var(--surface-nav);
  border-right: 1px solid var(--color-border);
  transition: width var(--sidebar-motion);
}
.sidebar-heading { position: relative; flex-shrink: 0; height: 72px; margin-bottom: 10px; }
.sidebar-brand { display: flex; align-items: center; gap: 8px; min-width: 0; width: fit-content; padding-left: 4px; text-decoration: none; transition: gap var(--sidebar-motion); }
.sidebar-label {
  max-width: 160px;
  white-space: nowrap;
  overflow: hidden;
  opacity: 1;
  transition: max-width var(--sidebar-motion), opacity 160ms ease, transform var(--sidebar-motion), visibility 160ms;
}
.sidebar-brand img { width: 40px; height: 40px; object-fit: contain; flex-shrink: 0; }
.sidebar-brand span { font-family: var(--font-serif); font-size: 21px; font-weight: 700; }
.sidebar-collapse, .sidebar-logout {
  display: inline-flex; align-items: center; justify-content: center;
  flex-shrink: 0; width: 30px; height: 32px; padding: 0;
  border: 0; border-radius: 8px; background: transparent; color: var(--color-ink-muted); cursor: pointer;
}
.sidebar-collapse { position: absolute; top: 4px; right: 0; transition: top var(--sidebar-motion), right var(--sidebar-motion); }
.sidebar-nav { display: flex; flex-direction: column; gap: 8px; }
.sidebar-link {
  display: flex; align-items: center; gap: 12px; min-height: 46px; padding: 0 14px;
  border-radius: 10px; color: var(--color-ink-sub); text-decoration: none; font-size: 14px;
  transition: background .15s, color .15s, padding var(--sidebar-motion), gap var(--sidebar-motion);
}
.sidebar-link svg { flex-shrink: 0; }
.sidebar-link:hover, .sidebar-collapse:hover, .sidebar-logout:hover { background: var(--color-primary-fade); color: var(--color-primary); }
.sidebar-link.is-active { color: var(--color-primary-deep); background: var(--color-primary-light); font-weight: 650; }
.sidebar-link:focus-visible, .sidebar-collapse:focus-visible, .sidebar-logout:focus-visible, .sidebar-brand:focus-visible {
  outline: 2px solid var(--color-primary); outline-offset: 3px;
}
/* ── 会话历史（侧边栏、素材按钮下方） ── */
.sidebar-sessions {
  flex: 1 1 auto;
  min-height: 0;
  display: flex;
  flex-direction: column;
  margin-top: 18px;
  padding-top: 14px;
  border-top: 1px solid var(--color-border);
  overflow: hidden;
}
.sessions-head {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 0 8px 8px;
  color: var(--color-ink-muted);
}
.sessions-head-icon { flex: none; }
.sessions-head .sidebar-label {
  flex: 1 1 auto;
  font-size: 12px;
  font-weight: 650;
  letter-spacing: 0.3px;
}
/* 「+」只是一个图标：不要按钮底色和描边，hover 只变色。
   默认焦点框会画成一个灰方块（截图里那个灰底就是它），这里换成极轻的青色描边。 */
.sessions-new {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  flex: none;
  width: 20px;
  height: 20px;
  padding: 0;
  border: 0;
  background: transparent;
  color: var(--color-ink-muted);
  cursor: pointer;
  transition: color 0.15s;
}
.sessions-new:hover { color: var(--color-primary); }
.sessions-new:focus-visible {
  outline: 1px solid var(--color-primary);
  outline-offset: 2px;
  border-radius: 4px;
}
.sessions-list {
  flex: 1 1 auto;
  min-height: 0;
  overflow-y: auto;
  display: flex;
  flex-direction: column;
  gap: 2px;
  padding: 0 2px;
  scrollbar-width: thin;
}
.session-item {
  position: relative;
  display: flex;
  align-items: center;
  gap: 8px;
  min-height: 34px;
  padding: 6px 10px;
  border-radius: 8px;
  color: var(--color-ink-sub);
  text-decoration: none;
  transition: background 0.15s, color 0.15s;
}
/* 悬停用中性底色：会话行里「选中」是青绿底，两个都染青绿时看起来像同时选中了两条。 */
.session-item:hover { background: var(--surface-sunken); color: var(--color-ink); }
.session-item.is-active { background: var(--color-primary-light); color: var(--color-primary-deep); }
.session-open {
  flex: 1 1 auto;
  min-width: 0;
  display: flex;
  align-items: center;
  color: inherit;
  text-decoration: none;
}
.session-open:focus-visible { outline: 2px solid var(--color-primary); outline-offset: 2px; border-radius: 4px; }
.session-title {
  flex: 1 1 auto;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-size: 13px;
}
.session-time {
  flex: none;
  font-size: 11px;
  color: var(--color-ink-muted);
  opacity: 0.85;
  transition: opacity 0.15s;
}
.session-item.is-active .session-time { color: var(--color-primary-deep); opacity: 0.75; }
/* 「…」按钮压在时间那一格上：悬停/选中/键盘聚焦时才出现，平时不占位、不挤标题 */
.session-more {
  position: absolute;
  right: 4px;
  top: 50%;
  transform: translateY(-50%);
  display: grid;
  place-items: center;
  width: 24px;
  height: 24px;
  padding: 0;
  border: 0;
  border-radius: 6px;
  background: var(--color-primary-fade);
  color: var(--color-ink-sub);
  cursor: pointer;
  opacity: 0;
  /* 隐藏时不可点：它压着时间那一格，避免看不见却能点开菜单 */
  pointer-events: none;
  transition: opacity 0.15s, background 0.15s, color 0.15s;
}
.session-item:hover .session-more,
.session-item.is-active .session-more,
.session-more:focus-visible { opacity: 1; pointer-events: auto; }
.session-item:hover .session-time,
.session-item.is-active .session-time { opacity: 0; }
/* 触屏没有 hover：「…」常驻，时间让位 */
@media (hover: none) {
  .session-more { opacity: 1; pointer-events: auto; }
  .session-time { display: none; }
}
.session-more:hover { background: var(--color-primary-light); color: var(--color-primary); }
.session-more:focus-visible { outline: 2px solid var(--color-primary); outline-offset: 1px; }
/* 行内重命名输入框：和行同高，占满整行 */
.session-rename-input {
  flex: 1 1 auto;
  min-width: 0;
  height: 26px;
  padding: 0 8px;
  border: 1px solid var(--color-primary);
  border-radius: 6px;
  background: var(--color-card);
  color: var(--color-ink);
  font-family: var(--font-sans);
  font-size: 13px;
  outline: none;
  box-shadow: 0 0 0 2px var(--color-primary-fade);
}
.sessions-empty {
  margin: 4px 8px;
  font-size: 12px;
  color: var(--color-ink-muted);
}
/* ── 行内操作菜单（重命名 / 删除）── */
.session-menu {
  position: fixed;
  z-index: 3000;
  width: 148px;
  padding: 5px;
  box-sizing: border-box;
  border: 1px solid var(--color-border);
  border-radius: 12px;
  background: var(--surface-elevated);
  box-shadow: var(--shadow-card-hover);
  display: flex;
  flex-direction: column;
  gap: 1px;
}
.session-menu-item {
  display: flex;
  align-items: center;
  gap: 9px;
  width: 100%;
  padding: 7px 9px;
  border: 0;
  border-radius: 8px;
  background: transparent;
  color: var(--color-ink);
  font-family: var(--font-sans);
  font-size: 13px;
  line-height: 20px;
  text-align: left;
  cursor: pointer;
  transition: background 0.12s, color 0.12s;
}
.session-menu-item svg { flex: none; color: var(--color-ink-sub); }
.session-menu-item:hover { background: var(--color-primary-fade); color: var(--color-primary); }
.session-menu-item:hover svg { color: var(--color-primary); }
.session-menu-item.danger { color: var(--color-error); }
.session-menu-item.danger svg { color: var(--color-error); }
.session-menu-item.danger:hover { background: var(--color-error-fade); color: var(--color-error); }
.session-menu-item.danger:hover svg { color: var(--color-error); }
.session-menu-item:focus-visible { outline: 2px solid var(--color-primary); outline-offset: -2px; }
/* 收起态：会话历史是纯文本列表，窄栏下整段隐藏，避免挤压出乱排版 */
.is-collapsed .sidebar-sessions { display: none; }
@media (max-width: 900px) {
  .sidebar-sessions { display: none; }
}

.sidebar-bottom { margin-top: auto; padding-top: 40px; }.sidebar-preferences { display: flex; align-items: center; justify-content: flex-end; padding: 10px 8px; color: var(--color-ink-sub); font-size: 12px; }
.sidebar-preferences > .sidebar-label { margin-right: auto; }
.sidebar-account { position: relative; height: 88px; box-sizing: border-box; padding: 16px 8px 0; border-top: 1px solid var(--color-border); }
.sidebar-profile { display: flex; min-width: 0; align-items: center; gap: 10px; padding-right: 30px; transition: gap var(--sidebar-motion), padding var(--sidebar-motion); }
.sidebar-logout { position: absolute; right: 8px; top: 16px; transition: top var(--sidebar-motion); }
.sidebar-avatar { display: flex; align-items: center; justify-content: center; flex-shrink: 0; width: 32px; height: 32px; border-radius: 50%; background: var(--color-primary-light); color: var(--color-primary); }
.sidebar-username { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; font-size: 13px; }
.sidebar-login { border-top: 1px solid var(--color-border); border-radius: 0; }
.is-collapsed .sidebar-label { max-width: 0; opacity: 0; transform: translateX(-6px); visibility: hidden; }
.is-collapsed .sidebar-brand { gap: 0; }
.is-collapsed .sidebar-collapse { top: 46px; right: 9px; }
.is-collapsed .sidebar-link { padding-inline: 13px; gap: 0; }
.is-collapsed .sidebar-profile { gap: 0; padding-right: 0; }
.is-collapsed .sidebar-logout { top: 56px; }
@media (max-width: 900px) {
  .app-shell { --sidebar-width: 68px; }
  .app-shell.is-collapsed { --sidebar-width: 68px; }
  .app-sidebar { padding: 18px 10px 14px; }
  .sidebar-label, .sidebar-collapse { display: none; }
  .sidebar-heading, .is-collapsed .sidebar-heading { height: 40px; margin-bottom: 32px; }
  .sidebar-brand { gap: 0; }
  .sidebar-link, .is-collapsed .sidebar-link { padding: 0; gap: 0; justify-content: center; }
  .sidebar-preferences { padding: 10px 0; justify-content: center; }
  .sidebar-profile { gap: 0; padding-right: 0; }
  .sidebar-logout { top: 56px; }
}
.app-shell.is-login { --sidebar-width: 0px; }
.is-login .app-content { transition: none; }
</style>
