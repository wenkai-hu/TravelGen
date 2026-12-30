// Agent 会话状态（模块级单例）：切换路由不丢，刷新页面也能从 sessionStorage 恢复。
//
// 为什么放在组件外面：/api/agent/brief 是无状态的——每一轮都由前端把 messages + draft
// 重新寄过去，后端没有 thread_id、没有落库。所以「前端这份状态」本身就是当前架构下的
// 会话；把它挂在 AgentView 里，组件卸载就没了，既难调试，也让流式回复跑完没地方落。
//
// 将来做真正的会话历史（服务端 threads/messages）时，只需要把 hydrate()/saveNow()
// 换成 API 读写，数据形状和组件层都不用动——这里就是那个预留的接口。
import { computed, reactive, ref, watch } from "vue";
import {
  createVoiceCandidate,
  getAgentMedia,
  getAgentVoiceCandidates,
  getProject,
  refreshBgmRecommendations,
  saveAgentSession,
  streamAgentBrief,
  streamAgentChat,
  streamAgentCopywriting,
  streamAgentCopywritingConfirm,
  streamAgentMediaConfirm,
  streamAgentPlan,
  streamAgentPlanConfirm,
  streamAgentReferenceConfirm,
  streamAgentReferences,
  streamAgentReferenceSearch,
  streamAgentRender,
  streamAgentStoryboardConfirm,
  uploadVoice,
} from "../api";

const STORAGE_KEY = "travelgen.agent.session.v1";
// 上一次成功落库的那份快照的指纹：刷新后如果本地现场没变，就不用再写一次后端。
const SYNCED_KEY = "travelgen.agent.synced.v1";
const STORAGE_VERSION = 1;
// sessionStorage 配额约 5MB（按字符折算），留足余量；超限就放弃持久化，
// 只保留内存态，避免 setItem 抛错把调试流程打断。
const STORAGE_MAX_CHARS = 1_500_000;

export const messages = ref([]);
export const draft = ref({});
export const inputText = ref("");
export const sending = ref(false);
// 自定义音色：生成样本 / 上传自己的录音都是异步长任务，按钮转圈状态放在 store 里，
// 这样中途切到工作台再回来，操作状态和候选进度都还在。
export const customVoiceBusy = ref(false);
export const voiceUploadBusy = ref(false);

const DEFAULT_CUSTOM_VOICE = "温暖、自然、像真实旅行讲述者，普通话清晰但不过度播音";
const MAX_VOICE_BYTES = 25 * 1024 * 1024;
// 只影响发送条上显示的名字，但属于「会话表单状态」，一起持久化才不会切页后跳回默认。
export const pickedModel = ref("seedance-2.0");

export const started = computed(() =>
  messages.value.some((m) => m.role === "user"),
);

// 阶段②之后进入「项目模式」：对话继续，但推进由卡片驱动。
// step: 1=整理参数 2=内容骨架 3=参考图 4=文案 5=分镜 6=音色配乐 7=生成中 8=成片
export const projectId = ref("");
export const step = ref(1);

// ── 会话历史：当前这条对话的服务端落库 id（s_ 前缀） ──
// 前端仍是会话状态的唯一「现场」；sessionId 只用来把这份状态按防抖节奏同步到后端，
// 让侧边栏能罗列历史、点开能回看整个流程。刷新后从 sessionStorage 恢复同一个 id，
// 继续编辑时更新的是同一条记录，不会越存越多。
export const sessionId = ref("");

// 这条会话是否「真的有内容」：只有真有内容才值得成为一条会话历史。
// 「+ 新会话」只是把现场清空，用户在这之后可能一句话都没说就切走了；
// 这种空壳一旦落库，侧边栏每点一次「+」就多一条「新会话 刚刚」。
// 判据和「首屏引导 → 正常对话」一致：有用户消息（或已有答复），或已进入项目模式。
// （空 assistant 占位 / 只有流式思考块不算——那必然伴随一条用户消息或项目。）
export function sessionHasContent() {
  if (projectId.value) return true;
  return messages.value.some(
    (m) =>
      String(m?.content || "").trim() !== "" ||
      String(m?.answer || "").trim() !== "",
  );
}

let seq = 0;
const uid = () => `m${Date.now()}_${seq++}`;

function newSessionId() {
  return `s_${Date.now().toString(36)}${Math.random().toString(36).slice(2, 8)}`;
}

function ensureSessionId() {
  if (!sessionId.value) sessionId.value = newSessionId();
}

// 会话标题：第一条用户消息，其次主题/地点，兜底「新会话」。列表里要短，这里先截断。
export function sessionTitle() {
  const firstUser = messages.value.find((m) => m.role === "user");
  const text = String(
    firstUser?.content || draft.value?.theme || draft.value?.location || "",
  ).trim();
  if (!text) return "新会话";
  return text.length > 32 ? `${text.slice(0, 32)}…` : text;
}

export function sessionStatus() {
  return step.value >= 8 ? "completed" : "active";
}

// 服务端快照：与 snapshot() 同源，只是多包了一层字段语义。
function sessionPayload() {
  return {
    title: sessionTitle(),
    status: sessionStatus(),
    project_id: projectId.value || null,
    data: {
      messages: messages.value,
      draft: draft.value,
      step: step.value,
      picked_model: pickedModel.value,
    },
  };
}

// 和后端对齐过的最后一份快照（只用于判断「要不要写回去」）。
// 打开一条历史会话时，前端会把快照抹平回填（running/editing 归零、补默认字段），
// 深度监听随后会触发一次保存 —— 内容其实一点没变，不该再 POST 一遍。
// 不记这份基准，就会出现「只是点开看一眼，后端 updated_at 变『刚刚』、列表跳位」。
let syncedSnapshot = "";

// 指纹里要忽略的瞬时字段：和后端 _SESSION_TRANSIENT_KEYS 一一对应。
// 打开历史会话 / 刷新恢复时前端会把这些抹平再回填（running→false、补 editing:false
// 等），内容其实一点没变；不忽略的话，恢复后算出的指纹和落库时的对不上，
// 于是「只是刷新一下 / 点一下新会话」都会把同一份内容重新 PUT 一遍。
const TRANSIENT_KEYS = new Set(["running", "editing", "editBuf", "open", "startedAt"]);

function stripTransient(value) {
  if (Array.isArray(value)) return value.map(stripTransient);
  if (value && typeof value === "object") {
    const out = {};
    for (const [k, v] of Object.entries(value)) {
      if (!TRANSIENT_KEYS.has(k)) out[k] = stripTransient(v);
    }
    return out;
  }
  return value;
}

function payloadKey(payload) {
  try {
    return JSON.stringify(stripTransient(payload));
  } catch {
    return "";
  }
}

// 打开会话后把当前状态记为「已对齐」：接下来的自动保存只要内容没变就不发请求。
// 这份状态本来就是从后端读来的，记上指纹后刷新也不会再补写一次。
function markSessionSynced() {
  syncedSnapshot = payloadKey(sessionPayload());
  if (!syncedSnapshot) return;
  try {
    sessionStorage.setItem(SYNCED_KEY, syncedSnapshot);
  } catch {
    /* 隐私模式等场景忽略 */
  }
}

// 把当前会话同步到后端。会话历史是增强能力：失败静默，绝不影响正在进行的流式对话。
async function pushToBackend() {
  if (!sessionId.value || typeof window === "undefined") return;
  // 空会话不写后端：否则「+ 新会话」后那次自动保存就会凭空创建一条「新会话」记录。
  // 不更新 syncedSnapshot —— 等真有第一条消息时指纹自然对不上，照常落库。
  if (!sessionHasContent()) return;
  const payload = sessionPayload();
  const key = payloadKey(payload);
  if (key && key === syncedSnapshot) return;
  try {
    await saveAgentSession(sessionId.value, payload);
    if (key) {
      syncedSnapshot = key;
      try {
        sessionStorage.setItem(SYNCED_KEY, key);
      } catch {
        /* 配额溢出 / 被禁用：指纹记不住就退化成每次多写一次 */
      }
    }
  } catch {
    /* 未登录/断网/后端旧版本都忽略；页面与登录态各自处理自己的善后 */
  }
}

// 401 的善后（清 token、跳登录、弹提示）只有「还在页面上」的组件能做，
// 所以用注入回调，而不是让 store 直接 import router（router → AgentView → store 会成环）。
let unauthorizedHandler = null;
export function setUnauthorizedHandler(fn) {
  unauthorizedHandler = fn;
}

/* ────────────────────────── 事件流 → 消息状态 ────────────────────────── */
function lastBlock(m, kind) {
  for (let i = m.blocks.length - 1; i >= 0; i--) {
    if (m.blocks[i].kind === kind) return m.blocks[i];
  }
  return null;
}

function openThinking(m) {
  const last = m.blocks[m.blocks.length - 1];
  if (last && last.kind === "thinking" && last.running) return last;
  const block = { kind: "thinking", text: "", running: true, open: false };
  m.blocks.push(block);
  return block;
}

/* ────────────────────────── 阶段⑥：音色/配乐卡数据 ────────────────────────── */
// 同一张卡会被「首次出卡（SSE）」和「刷新/上传/轮询（GET）」重复填充：
// 列表用后端最新值，用户的选择和已填的音色描述必须保留。
export function applyMedia(m, data) {
  const prev = m.media || null;
  const voices = data.voices || [];
  const currentVoiceId = data.current_voice_id || "";
  const musicStatus = data.current_music_status || "none";
  m.media = {
    voices,
    bgm: data.bgm || [],
    library_voices: data.library_voices || [],
    voice_candidates: data.voice_candidates || [],
    current_voice: data.current_voice || null,
    current_voice_id: currentVoiceId,
    current_music_status: musicStatus,
    current_bgm_id: data.current_bgm_id || "",
    // 首次出卡：沿用项目已确认的音色，否则默认第一条预设（和改造前的行为一致）。
    _voice_id: prev ? prev._voice_id : currentVoiceId || voices[0]?.voice_id || "",
    _voice_task_id: prev ? prev._voice_task_id || "" : "",
    _voice_tab: prev?._voice_tab || "preset",
    _custom_description: prev?._custom_description ?? DEFAULT_CUSTOM_VOICE,
    _bgm_id: prev ? prev._bgm_id : data.current_bgm_id || "",
    _explicit_none: prev
      ? prev._explicit_none
      : musicStatus === "explicit_none" || !data.current_bgm_id,
    // AI 选曲建议（工作台「AI 选曲方向」）：请求后轮询刷新会带上
    _music_recommendation_status: data.music_recommendation_status || "none",
    _music_recommendation: data.music_recommendation || null,
    _music_recommendation_warning: data.music_recommendation_warning || "",
  };
  // 之前选的音色被删掉了：退回项目当前音色 / 第一条预设，避免确认时提交空选择。
  if (!m.media._voice_id) {
    m.media._voice_id = currentVoiceId || voices[0]?.voice_id || "";
  }
}

// ── 卡片层级与「改了上游 → 下游标失效」 ──
const CARD_ORDER = {
  params: 1, plan: 2, references: 3, copywriting: 4,
  storyboard: 5, media: 6, segments: 7, finalVideo: 8,
};

// 找到「持有某张卡」的那条 assistant 消息（改卡事件要更新它，而不是新起一张卡）。
function cardOwner(kind) {
  for (let i = messages.value.length - 1; i >= 0; i--) {
    const m = messages.value[i];
    if (m.role === "assistant" && m[kind]) return m;
  }
  return null;
}

// 上游卡被改/回退后，把比它更靠后的卡标成「已失效」。
function markDownstreamStale(card) {
  const base = CARD_ORDER[card] || 0;
  for (const m of messages.value) {
    if (m.role !== "assistant") continue;
    for (const key of ["plan", "references", "copywriting", "storyboard", "media", "segmentResults", "finalVideo"]) {
      if (m[key] && (CARD_ORDER[key] || 0) > base) m._stale = true;
    }
  }
}

// 后端 edit_* 会返回 invalidated（真正被作废的卡）；按它精确标失效，
// 避免「只改风格也把参考图/文案标成失效」这种误伤。
const INVALIDATED_CARD_KEYS = {
  references: "references",
  copywriting: "copywriting",
  storyboard: "storyboard",
  media: "media",
  segments: "segmentResults",
  finalVideo: "finalVideo",
};

function markCardsStale(cards) {
  const keys = new Set(
    (cards || []).map((card) => INVALIDATED_CARD_KEYS[card]).filter(Boolean),
  );
  if (!keys.size) return;
  for (const m of messages.value) {
    if (m.role !== "assistant") continue;
    for (const key of keys) {
      if (m[key]) m._stale = true;
    }
  }
}

export function handleEvent(m, ev) {
  switch (ev.type) {
    case "thinking_start":
      m.running = true;
      openThinking(m);
      break;
    case "thinking": {
      const block = openThinking(m);
      block.text += ev.text || "";
      break;
    }
    case "thinking_end": {
      const block = lastBlock(m, "thinking");
      if (block) block.running = false;
      break;
    }
    case "tool_call": {
      const block = lastBlock(m, "thinking");
      if (block) block.running = false;
      m.blocks.push({
        kind: "tool",
        name: ev.name,
        args: ev.arguments || {},
        summary: "",
        ok: true,
        running: true,
      });
      break;
    }
    case "tool_result": {
      for (let i = m.blocks.length - 1; i >= 0; i--) {
        const b = m.blocks[i];
        if (b.kind === "tool" && b.name === ev.name && b.running) {
          b.running = false;
          b.ok = ev.ok !== false;
          b.summary = ev.summary || "";
          break;
        }
      }
      break;
    }
    case "answer":
      m.answer += ev.text || "";
      break;
    case "promote_answer": {
      // 该轮没有工具调用：刚流出的文本其实是答复，从思考块挪到正文
      const block = lastBlock(m, "thinking");
      if (block) {
        m.answer += block.text;
        m.blocks = m.blocks.filter((b) => b !== block);
      }
      if (ev.text && !m.answer) m.answer = ev.text;
      break;
    }
    case "question":
      m.questions = (ev.questions || []).map((q) => ({ ...q, _answer: "" }));
      break;
    /* ── 阶段②（选图）事件 ── */
    case "phase": {
      // 进入一个新阶段：上一条过程行结束，本轮新起一条
      for (const b of m.blocks) b.running = false;
      m.blocks.push({
        kind: "phase",
        text: ev.text || "",
        progress: "",
        running: ev.running !== false,
        // 秒数由前端本地累加（见 AgentView 的 phaseProgressText）：
        // 服务端事件间隔会被同步调用拖长，靠事件里的「已 N 秒」会一跳几十秒。
        startedAt: ev.started_at || Date.now(),
      });
      break;
    }
    case "progress": {
      const block = lastBlock(m, "phase");
      if (block) {
        block.progress = ev.text || "";
        if (ev.started_at) block.startedAt = ev.started_at;
      }
      break;
    }
    case "narration":
      // agent 的阶段解说：就是给用户看的话，直接进正文
      m.answer += ev.text || "";
      break;
    case "plan":
      // 内容骨架：大纲 / 镜头需求 / 风格卡，前端渲成可编辑卡
      m.plan = {
        outline: (ev.outline || []).map((o) => ({ ...o })),
        shots: (ev.shots || []).map((s) => ({ ...s })),
        style: { tone: "", people: "", ...(ev.style || {}) },
        duration_s: ev.duration_s || 0,
        dirty: false,
        locked: false,
      };
      break;
    case "references": {
      // 重新搜图会再出一张选图卡：旧卡的候选可能已经被替换/补搜，标失效，
      // 避免用户点旧卡上的「确认参考图」提交一批已经不存在的候选图。
      for (const prev of messages.value) {
        if (prev !== m && prev.role === "assistant" && prev.references) {
          prev._stale = true;
        }
      }
      m.references = {
        shots: ev.shots || [],
        recommended: ev.recommended || {},
        total: ev.total || 0,
      };
      // 默认采用 agent 的推荐（每个镜头搜索排序最靠前的一张），用户可点选替换
      const selection = {};
      for (const [index, candidateId] of Object.entries(ev.recommended || {})) {
        if (candidateId) selection[index] = candidateId;
      }
      m.selection = selection;
      break;
    }
    case "copywriting":
      m.copywriting = {
        text: ev.text || "",
        titles: ev.titles || [],
        paragraphs: ev.paragraphs || [],
        locked: false,
      };
      break;
    case "storyboard":
      m.storyboard = {
        theme: ev.theme || "",
        shots: (ev.shots || []).map((s) => ({ ...s, camera: { ...(s.camera || {}) } })),
        locked: false,
      };
      break;
    case "media":
      applyMedia(m, ev);
      break;
    case "segments":
      m.segmentResults = ev.items || [];
      m.segmentCounts = { completed: ev.completed || 0, failed: ev.failed || 0 };
      break;
    case "final":
      m.finalVideo = ev.video || {};
      break;
    case "card_updated": {
      const owner = cardOwner(ev.card);
      if (!owner) break;
      if (ev.card === "media") {
        applyMedia(owner, ev);
      } else if (ev.card === "plan") {
        owner.plan = {
          outline: (ev.outline || []).map((o) => ({ ...o })),
          shots: (ev.shots || []).map((s) => ({ ...s })),
          style: { tone: "", people: "", ...(ev.style || {}) },
          duration_s: ev.duration_s || 0,
          dirty: true,
          locked: false,
        };
      } else if (ev.card === "copywriting") {
        owner.copywriting = {
          text: ev.text || "",
          titles: ev.titles || [],
          paragraphs: ev.paragraphs || [],
          locked: false,
        };
      } else if (ev.card === "storyboard") {
        owner.storyboard = {
          theme: ev.theme || "",
          shots: (ev.shots || []).map((s) => ({ ...s, camera: { ...(s.camera || {}) } })),
          locked: false,
        };
      }
      owner._aiEdited = ev.summary || "已按你的要求修改";
      if (Array.isArray(ev.invalidated) && ev.invalidated.length) {
        markCardsStale(ev.invalidated);
      } else {
        markDownstreamStale(ev.card);
      }
      break;
    }
    case "rollback": {
      step.value = ev.to || step.value;
      const cardByStep = { 2: "plan", 3: "references", 4: "copywriting", 5: "storyboard", 6: "media" };
      const card = cardByStep[ev.to];
      if (card) {
        const owner = cardOwner(card);
        if (owner?.[card]) {
          if (card !== "media") owner[card].locked = false;
        }
        if (owner) {
          owner._stale = false;
          owner._aiEdited = "";
        }
        markDownstreamStale(card);
      }
      break;
    }
    case "stage": {
      // 服务端解析出的真实阶段：改文案/改骨架会让下游作废，前端 step 必须跟着回退，
      // 否则输入框提示、卡片按钮和下一轮请求都会带着过期阶段。
      const next = Number(ev.step);
      if (Number.isInteger(next) && next >= 1 && next !== step.value) {
        step.value = next;
      }
      break;
    }
    case "done":
      m.running = false;
      for (const b of m.blocks) b.running = false;
      if (ev.fields && Object.keys(ev.fields).length) {
        draft.value = ev.fields;
        if (ev.status === "completed") m.fields = ev.fields;
      }
      if (ev.status === "awaiting_brief_confirm") step.value = 2;
      if (ev.status === "awaiting_reference_confirm") step.value = 3;
      if (ev.status === "awaiting_copywriting_confirm") step.value = 4;
      if (ev.status === "awaiting_storyboard_confirm") step.value = 5;
      if (ev.status === "awaiting_media_confirm") step.value = 6;
      if (ev.status === "video_ready") {
        step.value = 7;
        m.renderReady = true;
      }
      if (ev.status === "completed") step.value = 8;
      break;
    case "error":
      m.error = true;
      m.answer += (m.answer ? "\n\n" : "") + `⚠️ ${ev.message}`;
      break;
    default:
      break;
  }
}

/* ────────────────────────── 发送 ────────────────────────── */
// 只要能进上下文的对话：用户原话 + 已经有答复的 assistant 消息。
export function visibleHistory() {
  return messages.value
    .filter(
      (m) =>
        m.role === "user" ||
        (m.role === "assistant" && (m.answer || "").trim()),
    )
    .map((m) => ({ role: m.role, content: m.content || m.answer }));
}

// 流式请求挂在模块作用域而不是组件里：切到工作台再回来，回复还在继续跑。
// generation 用来作废旧流：退出登录/新会话清空后，旧请求晚到的 token 不能再写进新会话。
let generation = 0;

function makeAssistant() {
  // 必须是 reactive：事件回调直接改这个对象，普通对象改完不会触发重渲染，
  // 会导致整条回复要等最后 sending 变化才一次性出现（看起来就不是流式）。
  return reactive({
    id: uid(),
    role: "assistant",
    blocks: [],
    answer: "",
    running: true,
    questions: [],
    fields: null,
    error: false,
    references: null,
    selection: {},
    plan: null,
    copywriting: null,
    storyboard: null,
    media: null,
    segmentResults: null,
    segmentCounts: null,
    finalVideo: null,
    renderReady: false,
  });
}

// 三个阶段的流式请求共用：统一处理 401、旧流作废、running/sending 收尾。
// 当前正在跑的动作（brief / plan / references / copywriting / storyboard / media / render）。
// 每个卡片的按钮只认自己那一步：不能因为别的步骤在跑，就把已经做完的按钮又转起来。
export const pendingAction = ref("");

async function streamInto(assistant, runner, action = "") {
  const gen = generation;
  sending.value = true;
  pendingAction.value = action;
  try {
    await runner((ev) => {
      if (gen !== generation) return; // 会话已被清空：丢弃旧流的增量
      handleEvent(assistant, ev);
    });
  } catch (e) {
    if (gen !== generation) return;
    assistant.error = true;
    assistant.answer +=
      (assistant.answer ? "\n\n" : "") + `⚠️ ${e.message || "请求失败"}`;
    if (e.status === 401) unauthorizedHandler?.();
  } finally {
    if (gen === generation) {
      assistant.running = false;
      sending.value = false;
      pendingAction.value = "";
    }
  }
}

export async function sendMessage(text) {
  const content = String(text ?? inputText.value).trim();
  if (!content || sending.value) return;
  inputText.value = "";
  ensureSessionId(); // 第一条消息即开启一条可回看的会话记录
  messages.value.push({ id: uid(), role: "user", content });
  const assistant = makeAssistant();
  messages.value.push(assistant);
  await streamInto(
    assistant,
    (onEvent) =>
      streamAgentBrief(
        { messages: visibleHistory(), draft: draft.value },
        { onEvent },
      ),
    "brief",
  );
}

// 项目模式下（step>=2）的自然语言对话：统一走 /api/agent/chat（编排者循环）。
export async function sendAgentMessage(text) {
  const content = String(text ?? inputText.value).trim();
  if (!content || sending.value || !projectId.value) return;
  // 只带最近 20 条对话文本；卡片全文由后端从项目里按需读取，避免上下文爆炸。
  const prior = visibleHistory().slice(-20);
  inputText.value = "";
  ensureSessionId();
  messages.value.push({ id: uid(), role: "user", content });
  const assistant = makeAssistant();
  messages.value.push(assistant);
  await streamInto(
    assistant,
    (onEvent) =>
      streamAgentChat(
        { project_id: projectId.value, message: content, step: step.value, history: prior },
        { onEvent },
      ),
    "chat",
  );
}

/* ────────────────────────── 阶段②：内容骨架 → 实景图 ────────────────────────── */
// 项目创建后进入：先生成内容骨架给用户改，确认后才检索实景图。
export async function startReferences(pid) {
  if (!pid || sending.value) return;
  projectId.value = pid;
  step.value = 2;
  const assistant = makeAssistant();
  messages.value.push(assistant);
  await streamInto(
    assistant,
    (onEvent) =>
      streamAgentPlan(pid, { messages: visibleHistory() }, { onEvent }),
    "plan",
  );
}

// 用户改完骨架点「确认骨架」：应用修改 → 检索实景图 → 出选图卡。
export async function confirmPlan(m) {
  if (!projectId.value || sending.value || !m?.plan) return;
  const plan = m.plan;
  plan.locked = true;
  const patch = {
    outline: plan.outline.map((o, i) => ({
      index: i,
      section: o.section,
      title: o.title,
      content: o.content,
      duration_s: Number(o.duration_s) || 0,
    })),
    shots: plan.shots.map((s) => ({
      shot_index: s.shot_index,
      subject: s.subject,
      shot_size: s.shot_size,
      time_of_day: s.time_of_day,
    })),
    style: { tone: plan.style?.tone || "", people: plan.style?.people || "" },
  };
  step.value = 3;
  const assistant = makeAssistant();
  messages.value.push(assistant);
  await streamInto(
    assistant,
    (onEvent) =>
      streamAgentPlanConfirm(projectId.value, patch, { onEvent }),
    "references",
  );
}

// 用户点「确认参考图」：按当前选择做 VLM 分析并生成文案。
export async function confirmReferenceSelection(m) {
  if (!projectId.value || sending.value) return;
  const selection = {};
  for (const [index, candidateId] of Object.entries(m?.selection || {})) {
    if (candidateId) selection[index] = candidateId;
  }
  if (!Object.keys(selection).length) return;
  m.references = m.references ? { ...m.references, locked: true } : null;
  const assistant = makeAssistant();
  messages.value.push(assistant);
  await streamInto(
    assistant,
    (onEvent) =>
      streamAgentReferenceConfirm(projectId.value, selection, { onEvent }),
    "copywriting",
  );
}

/* ────────────────────────── 阶段③-重新找图 ────────────────────────── */
// 选图卡上的「补搜缺图镜头 / 重新找图」：走专门的重新检索接口，不经过编排模型，
// 只更新选图卡、不推进阶段（模型那边的 search_references 工具共用同一段后端逻辑）。
// 缺图镜头只有一个时只补搜该镜头，否则补搜所有缺图镜头；每个镜头都有图则整份换一批。
export async function retryReferenceSearch(m) {
  if (!projectId.value || sending.value || !m?.references) return false;
  const missing = (m.references.shots || [])
    .filter((g) => !(g.candidates || []).length)
    .map((g) => g.shot_index)
    .filter((index) => index !== null && index !== undefined);
  const shotIndex = missing.length === 1 ? missing[0] : null;
  const assistant = makeAssistant();
  messages.value.push(assistant);
  await streamInto(
    assistant,
    (onEvent) =>
      streamAgentReferenceSearch(
        projectId.value,
        { shot_index: shotIndex },
        { onEvent },
      ),
    "references",
  );
  return true;
}

/* ────────────────────────── 阶段④：文案 ────────────────────────── */
// 用户改完文案点「确认文案」：应用 → 生成分镜 → 出分镜卡。
export async function confirmCopywriting(m) {
  if (!projectId.value || sending.value || !m?.copywriting) return;
  const text = m.copywriting.text;
  m.copywriting.locked = true;
  step.value = 5;
  const assistant = makeAssistant();
  messages.value.push(assistant);
  await streamInto(
    assistant,
    (onEvent) =>
      streamAgentCopywritingConfirm(projectId.value, text, { onEvent }),
    "storyboard",
  );
}

/* ────────────────────────── 阶段⑤：分镜 → 音色配乐 ────────────────────────── */
export async function confirmStoryboard(m) {
  if (!projectId.value || sending.value || !m?.storyboard) return;
  m.storyboard.locked = true;
  step.value = 6;
  const shots = m.storyboard.shots.map((s) => ({
    shot_id: s.shot_id,
    prompt: s.prompt,
    narration: s.narration,
    duration_s: Number(s.duration_s) || 0,
  }));
  const assistant = makeAssistant();
  messages.value.push(assistant);
  await streamInto(
    assistant,
    (onEvent) =>
      streamAgentStoryboardConfirm(projectId.value, shots, { onEvent }),
    "media",
  );
}

/* ────────────────────────── 阶段⑥：音色配乐 → 生成 ────────────────────────── */
export function setVoiceTab(m, tab) {
  if (m?.media) m.media._voice_tab = tab === "mine" ? "mine" : "preset";
}

// 预设 / 我的音色库：选中后清空候选任务号，确认时按 voice_id 解析。
export function selectMediaVoice(m, voiceId) {
  if (!m?.media || !voiceId) return;
  m.media._voice_id = voiceId;
  m.media._voice_task_id = "";
}

// 自定义候选：优先带 candidate_task_id，避免把它当成预设去查（后端会按任务解析）。
export function useVoiceCandidate(m, candidate) {
  if (!m?.media || candidate?.status !== "completed") return false;
  const voiceId = candidate.result?.voice_id;
  if (!voiceId) return false;
  m.media._voice_id = voiceId;
  m.media._voice_task_id = candidate.task_id;
  return true;
}

/* ── 自定义音色：候选轮询 ── */
// 生成一个候选是 Seedance 视频任务（约 1-2 分钟），只轮询轻量的候选接口；
// 定时器挂在模块级，切页/切工作台不会把正在生成的任务丢掉。
let candidateTimer = null;
let candidateStartedAt = 0;
let candidateFailures = 0;

function stopCandidatePolling() {
  if (candidateTimer) clearTimeout(candidateTimer);
  candidateTimer = null;
}

// 后端 Seedance 音色任务最多等 20 分钟；前端多等 5 分钟兜底，
// 到点还没结果就本地标成失败，避免按钮永远卡在「正在生成」。
const CANDIDATE_POLL_LIMIT_MS = 25 * 60 * 1000;

function candidatePollDelay() {
  // 网络抖动时退避到 15s，别在断网时每 2.5s 砸一次接口
  return Math.min(2500 * Math.max(1, 2 ** candidateFailures), 15000);
}

function failStaleCandidates(m) {
  for (const candidate of m?.media?.voice_candidates || []) {
    if (candidate.status !== "generating") continue;
    candidate.status = "failed";
    candidate.error = "生成超时，请重新生成";
  }
}

function candidatePollErrorText(error) {
  if (error.status === 404 && /请求失败/.test(error.message || "")) {
    // 后端还没重启、新接口没注册时就是这种 404；不提示的话界面会一直卡在「已提交」
    return "查询生成进度失败（HTTP 404）：后端可能还是旧版本，请重启后端服务，再点「重新查询」";
  }
  return `查询生成进度失败：${error.message || "网络异常"}，正在自动重试`;
}

async function pollCandidates(m) {
  candidateTimer = null;
  if (!projectId.value || !m?.media) return;
  if (Date.now() - candidateStartedAt > CANDIDATE_POLL_LIMIT_MS) {
    failStaleCandidates(m);
    return;
  }
  try {
    const data = await getAgentVoiceCandidates(projectId.value);
    candidateFailures = 0;
    if (!m.media) return;
    const previous = m.media.voice_candidates || [];
    const next = data.voice_candidates || [];
    m.media._candidate_poll_error = "";
    // 后端 200 但列表里没有刚提交的任务：任务可能丢了，明确标失败，别让「已提交」永久转圈
    const nextIds = new Set(next.map((item) => item.task_id));
    const missing = previous
      .filter((item) => item.status === "generating" && !nextIds.has(item.task_id))
      .map((item) => ({
        ...item,
        status: "failed",
        error: "后端没有找到这条生成任务，请重新生成",
      }));
    m.media.voice_candidates = [...next, ...missing];
    if (m.media.voice_candidates.some((c) => c.status === "generating")) {
      candidateTimer = setTimeout(() => pollCandidates(m), candidatePollDelay());
    }
  } catch (e) {
    if (e.status === 401) {
      unauthorizedHandler?.();
      return;
    }
    // 轮询失败必须让用户看见原因（后端旧版本 / 断网），否则界面看起来就是卡死
    if (m.media) m.media._candidate_poll_error = candidatePollErrorText(e);
    // 网络抖动不直接放弃：退避后继续，直到上面的总时长兜底
    candidateFailures += 1;
    candidateTimer = setTimeout(() => pollCandidates(m), candidatePollDelay());
  }
}

// 用户点「重新查询」：清掉错误、立即再拉一次（例如刚重启完后端）
export function retryCandidatePolling(m) {
  if (!m?.media) return;
  m.media._candidate_poll_error = "";
  candidateFailures = 0;
  candidateStartedAt = Date.now();
  if (candidateTimer) clearTimeout(candidateTimer);
  candidateTimer = setTimeout(() => pollCandidates(m), 0);
}

function startCandidatePolling(m) {
  stopCandidatePolling();
  candidateStartedAt = Date.now();
  candidateFailures = 0;
  candidateTimer = setTimeout(() => pollCandidates(m), 2000);
}

function resumeCandidatePollingIfNeeded(m) {
  if ((m?.media?.voice_candidates || []).some((c) => c.status === "generating")) {
    startCandidatePolling(m);
  }
}

export function stopMediaPolling() {
  stopCandidatePolling();
}

// 用文字描述生成一条自定义音色候选；返回创建结果，错误交给页面提示。
export async function generateCustomVoice(m) {
  const text = String(m?.media?._custom_description || "").trim();
  if (!projectId.value) throw new Error("会话还没有创建项目，请先确认分镜");
  if (!text) throw new Error("请先描述希望的声音");
  if (customVoiceBusy.value) return null;
  customVoiceBusy.value = true;
  try {
    const res = await createVoiceCandidate(projectId.value, text);
    if (m?.media) {
      m.media._candidate_poll_error = "";
      m.media.voice_candidates = [
        ...(m.media.voice_candidates || []).filter((c) => c.task_id !== res.task_id),
        {
          task_id: res.task_id,
          status: res.status || "generating",
          progress: res.progress || 0,
          message: "已提交，正在生成试听样本…",
          error: null,
          description: text,
          name: "自定义音色",
          result: {},
        },
      ];
      startCandidatePolling(m);
    }
    return res;
  } finally {
    customVoiceBusy.value = false;
  }
}

// 上传用户自己的录音：直接进音色库并选中，不经过 Seedance 生成。
export async function uploadOwnVoice(m, file) {
  if (!file) throw new Error("请先选择音频文件");
  if (!projectId.value) throw new Error("会话还没有创建项目");
  if (file.size > MAX_VOICE_BYTES) throw new Error("音频文件不能超过 25MB，请先裁剪成一小段人声");
  voiceUploadBusy.value = true;
  try {
    const name = file.name.replace(/\.[^.]+$/, "").trim().slice(0, 24) || "我上传的音色";
    const res = await uploadVoice(projectId.value, {
      file,
      name,
      description: "我上传的参考音频，可用于所有镜头",
    });
    const voice = res?.voice;
    if (voice && m?.media) {
      m.media.library_voices = [
        voice,
        ...(m.media.library_voices || []).filter((v) => v.voice_id !== voice.voice_id),
      ];
      m.media._voice_id = voice.voice_id;
      m.media._voice_task_id = "";
      m.media._voice_tab = "mine";
    }
    return voice;
  } finally {
    voiceUploadBusy.value = false;
  }
}

// AI 选曲建议（对齐工作台「AI 选曲方向」）：请求后轮询媒体卡直到建议就绪。
export async function requestBgmRecommendation(m) {
  if (!projectId.value || !m?.media) return;
  if (m.media._music_recommendation_status === "recommending") return;
  m.media._music_recommendation_status = "recommending";
  m.media._music_recommendation = null;
  m.media._music_recommendation_warning = "";
  try {
    await refreshBgmRecommendations(projectId.value);
    for (let i = 0; i < 24; i++) {
      await new Promise((resolve) => setTimeout(resolve, 2000));
      const data = await getAgentMedia(projectId.value);
      const status = data.music_recommendation_status || "none";
      if (status === "ready" || status === "failed") {
        applyMedia(m, data);
        return;
      }
    }
    m.media._music_recommendation_status = "failed";
    m.media._music_recommendation_warning = "选曲建议超时，请稍后重试";
  } catch (e) {
    m.media._music_recommendation_status = "failed";
    m.media._music_recommendation_warning = e.message || "选曲建议生成失败";
  }
}

// 逐镜头生成结果（来自 GET 项目）：刷新后也能把「哪条镜头失败、为什么」补回来。
export function segmentResultsFromProject(project) {
  const segments = project?.storyboard?.segments || [];
  const results = project?.segment_results || {};
  const shots = {};
  for (const scene of project?.storyboard?.scenes || []) {
    for (const shot of scene.shot_list || []) shots[shot.shot_id] = shot;
  }
  // 参考图信息：优先用公开的 visual_assets.ref_images（url/地点名），
  // 老项目没有时退回 reference_assets（cached_url/title）。
  const refInfo = {};
  for (const ref of project?.visual_assets?.ref_images || []) {
    if (ref?.asset_id && ref.url) {
      refInfo[ref.asset_id] = {
        asset_id: ref.asset_id,
        url: ref.url,
        name: ref.name || "实景参考",
      };
    }
  }
  for (const asset of project?.reference_assets || []) {
    if (asset?.asset_id && !refInfo[asset.asset_id]) {
      const url = asset.cached_url || asset.image_url || "";
      if (url) {
        refInfo[asset.asset_id] = {
          asset_id: asset.asset_id,
          url,
          name: asset.title || asset.place_name || "实景参考",
        };
      }
    }
  }
  const referencesFor = (shotIds) => {
    const out = [];
    const seen = new Set();
    for (const sid of shotIds) {
      for (const assetId of shots[sid]?.reference_asset_ids || []) {
        if (seen.has(assetId) || !refInfo[assetId]) continue;
        seen.add(assetId);
        out.push(refInfo[assetId]);
      }
    }
    return out;
  };
  return segments.map((segment) => {
    const result = results[segment.segment_id] || {};
    const shotIds = segment.shot_ids || [];
    const textFor = (field) =>
      shotIds.map((sid) => shots[sid]?.[field] || "").filter(Boolean).join(" ").trim();
    return {
      segment_id: segment.segment_id,
      shot_ids: shotIds,
      status: result.status || segment.status || "pending",
      error: result.error || "",
      video_url: result.video_url || "",
      duration_ms: segment.duration_ms || 0,
      narration: textFor("narration"),
      prompt: textFor("prompt"),
      reference_images: referencesFor(shotIds),
    };
  });
}

async function refreshSegmentResultsIfAny(m) {
  if (!projectId.value || !m) return;
  try {
    const project = await getProject(projectId.value);
    const results = segmentResultsFromProject(project);
    // 还没开始生成的项目各镜头都是 pending，不要凭空长出一张结果卡
    if (!results.some((item) => item.status && item.status !== "pending")) return;
    m.segmentResults = results;
    m.segmentCounts = {
      completed: results.filter((item) => item.status === "completed").length,
      failed: results.filter((item) => item.status === "failed").length,
    };
    if (project.status === "video_ready" ||
        results.every((item) => item.status === "completed")) {
      m.renderReady = true;
      if (step.value < 7) step.value = 7;
    }
    if (project.status === "completed") step.value = 8;
  } catch {
    /* 结果卡是增强信息：后端不可用时不能反过来挡住音色卡恢复 */
  }
}

// 刷新/切回页面：音色卡没恢复出来就重拉一次；候选还在生成就接着轮询。
export async function resumeMediaIfNeeded() {
  if (!projectId.value || step.value < 6 || sending.value) return;
  // 确认音色后还会追加一条「正在生成」的 assistant 消息，所以不能只看最后一条：
  // 只要本会话里已经有音色卡，就复用它，避免刷新后冒出第二张可重复确认的卡。
  const existing = [...messages.value]
    .reverse()
    .find((m) => m.role === "assistant" && m.media);
  if (existing) {
    resumeCandidatePollingIfNeeded(existing);
    await refreshSegmentResultsIfAny(existing);
    return;
  }
  // 只在「等待确认音色」这一步补卡；镜头已开始生成后不该再冒出一张可重复确认的卡。
  if (step.value !== 6) return;
  const assistant = makeAssistant();
  messages.value.push(assistant);
  try {
    const data = await getAgentMedia(projectId.value);
    applyMedia(assistant, data);
    assistant.running = false;
    resumeCandidatePollingIfNeeded(assistant);
    await refreshSegmentResultsIfAny(assistant);
  } catch (e) {
    assistant.running = false;
    if (e.status === 401) {
      unauthorizedHandler?.();
      return;
    }
    assistant.error = true;
    const reason = e.status === 404 && /请求失败/.test(e.message || "")
      ? "音色配乐卡加载失败：后端可能还是旧版本，请重启后端服务后刷新页面"
      : e.message || "音色与配乐加载失败";
    assistant.answer += (assistant.answer ? "\n\n" : "") + `⚠️ ${reason}`;
  }
}

export async function confirmMedia(m) {
  if (!projectId.value || sending.value || !m?.media) return;
  // 确认后卡片的列表不再变化，先停轮询；正在生成的候选会在下次进卡时恢复。
  stopCandidatePolling();
  const payload = {
    voice_id: m.media._voice_id || null,
    // 自定义候选优先按任务号解析：它的 voice_id 不在预设目录里。
    candidate_task_id: m.media._voice_task_id || null,
    bgm_id: m.media._explicit_none ? null : m.media._bgm_id || null,
    explicit_none: !!m.media._explicit_none,
  };
  const assistant = makeAssistant();
  messages.value.push(assistant);
  await streamInto(
    assistant,
    (onEvent) => streamAgentMediaConfirm(projectId.value, payload, { onEvent }),
    "generate",
  );
}

/* ────────────────────────── 阶段⑦：合成成片 ────────────────────────── */
export async function startRender() {
  if (!projectId.value || sending.value) return;
  step.value = 8;
  const assistant = makeAssistant();
  messages.value.push(assistant);
  await streamInto(
    assistant,
    (onEvent) => streamAgentRender(projectId.value, { onEvent }),
    "render",
  );
}

// 会话里是否已经有这类卡片。不能只看最后一条：后面再聊几句、或者确认后再补一条
// assistant 消息，那张卡就不在末尾了 —— 只认末尾会把「这一步早就完成了」误判成
// 「缺卡」，于是每打开一次会话就把上一步重新跑一遍（还顺手改了会话内容）。
function hasAssistantCard(kind) {
  return messages.value.some((m) => m.role === "assistant" && m[kind]);
}

// 刷新/切页回来后接着当前步骤：按 step 重新拉取对应卡片（后端幂等）。
// 只有整条会话里都找不到那张卡（真的断在半路）时，才重跑这一步。
export async function resumeReferencesIfNeeded() {
  if (!projectId.value || step.value < 2 || sending.value) return;
  if (step.value === 2 && !hasAssistantCard("plan")) {
    await startReferences(projectId.value);
    return;
  }
  if (step.value === 3 && !hasAssistantCard("references")) {
    const assistant = makeAssistant();
    messages.value.push(assistant);
    // 补拉的是「实景参考图」这张卡：加载态挂在触发它的骨架卡上
    await streamInto(
      assistant,
      (onEvent) => streamAgentReferences(projectId.value, {}, { onEvent }),
      "references",
    );
    return;
  }
  if (step.value === 4 && !hasAssistantCard("copywriting")) {
    const assistant = makeAssistant();
    messages.value.push(assistant);
    // 补拉的是「旁白文案」这张卡：加载态挂在触发它的选图卡上
    await streamInto(
      assistant,
      (onEvent) => streamAgentCopywriting(projectId.value, {}, { onEvent }),
      "copywriting",
    );
    return;
  }
}

/* ────────────────────────── 新会话 ────────────────────────── */
// force：退出登录等场景要在流式进行中也能清空（此时旧流由 generation 作废）。
export function resetSession({ force = false } = {}) {
  if (sending.value && !force) return;
  // 先把当前这条落下再清：400ms 防抖窗口里刚说的一句话不能因为点「新会话」就丢
  saveNow();
  generation += 1;
  stopCandidatePolling();
  messages.value = [];
  draft.value = {};
  inputText.value = "";
  sending.value = false;
  pendingAction.value = "";
  projectId.value = "";
  step.value = 1;
  customVoiceBusy.value = false;
  voiceUploadBusy.value = false;
  // 新会话 = 一条新记录，但 id 是「惰性」的：等真有第一条消息（sendMessage/sendAgentMessage）
  // 再生成。这里立刻分配 id 的话，紧接着那次空快照自动保存就会凭空写出一条空记录
  // ——「每点一次 + 就多一条新会话」就是这么来的。
  // 旧会话已在 saveNow 里落库，清空 id 也保证后续内容不会追加到旧记录里。
  sessionId.value = "";
  syncedSnapshot = "";
  clearStored();
}

/* ────────────────────────── 打开历史会话（接着聊） ────────────────────────── */
// 把一条历史会话接回「当前会话」：之后这个页面就是正常的 Agent 对话，
// 输入框 / 各阶段卡片都能接着用，保存时也继续写回同一条记录（sessionId 不变）。
export function loadSessionSnapshot(session) {
  if (!session) return;
  // 换会话前先把上一条落库：400ms 防抖窗口里的最后几句话不能丢
  saveNow();
  generation += 1; // 作废旧流的迟到增量，避免写进刚载入的会话
  stopCandidatePolling();
  const data = session.data || {};
  messages.value = Array.isArray(data.messages)
    ? data.messages.map(reviveAssistant)
    : [];
  draft.value = data.draft && typeof data.draft === "object" ? { ...data.draft } : {};
  inputText.value = "";
  pickedModel.value = data.picked_model || "seedance-2.0";
  projectId.value = session.project_id || "";
  // step >= 2 是项目模式：输入框不可用，推进靠上方卡片（和当场对话时一致）
  step.value = Number(data.step) || 1;
  sessionId.value = session.id || "";
  sending.value = false;
  pendingAction.value = "";
  customVoiceBusy.value = false;
  voiceUploadBusy.value = false;
  // 只落本地：快照本来就是从后端读来的，打开一条会话不该反手写回去
  //（写回去会把 updated_at 顶成「刚刚」，侧边栏按更新时间倒序就会跳来跳去）。
  persistLocal();
  // 记下「已对齐」的基准：深度监听随后的自动保存只要内容没变就不发请求。
  markSessionSynced();
}

/* ────────────────────────── 持久化（sessionStorage） ────────────────────────── */
// 只存可 JSON 化的纯数据；running/editing 这类瞬时态在恢复时统一抹平：
// 刷新之后流已经断了，留着 running=true 只会让界面永远显示「正在思考…」。
function snapshot() {
  return JSON.stringify({
    v: STORAGE_VERSION,
    sessionId: sessionId.value,
    messages: messages.value,
    draft: draft.value,
    inputText: inputText.value,
    pickedModel: pickedModel.value,
    projectId: projectId.value,
    step: step.value,
  });
}

function clearStored() {
  try {
    sessionStorage.removeItem(STORAGE_KEY);
    sessionStorage.removeItem(SYNCED_KEY);
  } catch {
    /* 隐私模式等场景忽略 */
  }
}

// 只写本地（sessionStorage）：打开历史会话时用，不产生任何后端写入。
function persistLocal() {
  if (typeof window === "undefined") return;
  // 空会话不留快照：否则「新会话」之后 sessionStorage 里会留一份空壳，
  // 下次进来虽然也是空的，但排查问题时容易误判成「有历史」。
  const empty =
    messages.value.length === 0 &&
    !Object.keys(draft.value || {}).length &&
    !String(inputText.value || "").trim() &&
    !projectId.value;
  if (empty) {
    clearStored();
    return;
  }
  try {
    const raw = snapshot();
    if (raw.length > STORAGE_MAX_CHARS) {
      clearStored();
      return;
    }
    sessionStorage.setItem(STORAGE_KEY, raw);
  } catch {
    /* 配额溢出 / 被禁用：内存态照常工作 */
  }
}

function saveNow() {
  persistLocal();
  // 会话历史落库（防抖后）：与 sessionStorage 同源、同节奏，失败静默。
  pushToBackend();
}

let saveTimer = null;
function scheduleSave() {
  clearTimeout(saveTimer);
  saveTimer = setTimeout(saveNow, 400);
}

// 旧版本会话里存下的音色卡没有「我的音色 / 候选 / 描述」字段：
// 恢复时补默认值，避免升级后第一次刷新在模板里读 undefined.length。
// 会话历史回看（AgentView 的 historyId 模式）也复用它。
export function normalizeMedia(media) {
  if (!media) return null;
  return {
    voices: [],
    bgm: [],
    library_voices: [],
    voice_candidates: [],
    current_voice: null,
    current_voice_id: "",
    current_music_status: "none",
    current_bgm_id: "",
    ...media,
    _voice_task_id: media._voice_task_id || "",
    _voice_tab: media._voice_tab || "preset",
    _custom_description: media._custom_description ?? DEFAULT_CUSTOM_VOICE,
  };
}

function reviveAssistant(m) {
  if (!m || m.role !== "assistant") return m;
  return {
    ...m,
    running: false,
    blocks: (m.blocks || []).map((b) => ({ ...b, running: false })),
    questions: (m.questions || []).map((q) => ({ ...q })),
    media: normalizeMedia(m.media),
    editing: false,
    editBuf: null,
  };
}

function hydrate() {
  if (typeof window === "undefined") return;
  try {
    const raw = sessionStorage.getItem(STORAGE_KEY);
    if (!raw) return;
    const data = JSON.parse(raw);
    if (!data || data.v !== STORAGE_VERSION) return;
    if (Array.isArray(data.messages)) {
      messages.value = data.messages.map(reviveAssistant);
    }
    if (data.draft && typeof data.draft === "object") draft.value = data.draft;
    if (typeof data.inputText === "string") inputText.value = data.inputText;
    if (typeof data.pickedModel === "string") pickedModel.value = data.pickedModel;
    if (typeof data.projectId === "string") projectId.value = data.projectId;
    if (Number.isInteger(data.step)) step.value = data.step;
    if (typeof data.sessionId === "string" && data.sessionId) sessionId.value = data.sessionId;
  } catch {
    clearStored();
  }
}

hydrate();

// 页面加载后补一次后端同步：beforeunload 里的 fire-and-forget 可能没发出去，
// 这里用 sessionStorage 恢复出来的现场把会话记录对齐到后端（幂等，失败静默）。
// 上次成功落库的内容和恢复出来的一模一样时就不用再写：刷新页面不算一次「新活动」。
// 基线要读回内存（syncedSnapshot），不能只在下面比较一次：否则刷新后任何一次
// saveNow（比如点「+ 新会话」前把旧会话落下）都会把没变过的内容重新 PUT 一遍。
if (typeof window !== "undefined" && sessionId.value) {
  try {
    syncedSnapshot = sessionStorage.getItem(SYNCED_KEY) || "";
  } catch {
    syncedSnapshot = ""; // 隐私模式等场景：当作没同步过，照常补一次
  }
  const key = payloadKey(sessionPayload());
  if (!key || key !== syncedSnapshot) pushToBackend();
}

watch([messages, draft, inputText, pickedModel], scheduleSave, { deep: true });
// 400ms 防抖的尾巴：刷新/关标签前把最后一小段思考文本也落下来。
if (typeof window !== "undefined") {
  window.addEventListener("beforeunload", saveNow);
}
