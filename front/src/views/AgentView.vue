<script setup>
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from "vue";
import { useRouter } from "vue-router";
import {
  NButton,
  NInput,
  NInputNumber,
  NSelect,
  NSpin,
  useMessage,
} from "naive-ui";
import {
  PhArrowsClockwise,
  PhCaretDown,
  PhCheck,
  PhFilmSlate,
  PhFilmStrip,
  PhImage,
  PhLightbulb,
  PhListChecks,
  PhMagnifyingGlass,
  PhMicrophoneStage,
  PhMinus,
  PhMusicNotes,
  PhNotePencil,
  PhPaperPlaneTilt,
  PhPause,
  PhPencilSimple,
  PhPlay,
  PhPlus,
  PhSparkle,
  PhSpinnerGap,
  PhUploadSimple,
  PhWrench,
  PhX,
} from "@phosphor-icons/vue";
import logoUrl from "../images/logo.png";
import MarkdownText from "../components/MarkdownText.vue";
import ReferenceLibraryPicker from "../components/ReferenceLibraryPicker.vue";
import {
  addReferenceSource,
  createProject,
  createStoryboard,
  generateSegments,
  getAgentSession,
  getProject,
  mixRender,
  reopenPlan,
  setShotReferenceFromLibrary,
  updateShot,
  uploadShotReference,
} from "../api";
import { logout as clearSession } from "../auth";
// 会话状态放在组件外面：切路由不丢、刷新可恢复（详见 stores/agentSession.js 顶部说明）。
import {
  confirmCopywriting,
  confirmMedia,
  confirmPlan,
  confirmReferenceSelection,
  confirmStoryboard,
  customVoiceBusy,
  draft,
  generateCustomVoice,
  inputText,
  loadSessionSnapshot,
  messages,
  pendingAction,
  projectId,
  requestBgmRecommendation,
  resetSession,
  resumeMediaIfNeeded,
  resumeReferencesIfNeeded,
  retryCandidatePolling,
  retryReferenceSearch,
  segmentResultsFromProject,
  selectMediaVoice,
  sendAgentMessage,
  sendMessage,
  sending,
  sessionId,
  setUnauthorizedHandler,
  setVoiceTab,
  startReferences,
  startRender,
  started,
  step,
  uploadOwnVoice,
  useVoiceCandidate,
  voiceUploadBusy,
} from "../stores/agentSession";
import {
  ASPECT_RATIOS,
  AUDIENCE_PRESETS,
  DEFAULT_AUDIENCE,
  DEFAULT_LANGUAGE,
  DEFAULT_STYLE,
  DURATION_RANGE,
  RESOLUTIONS,
  SCENE_TYPES,
  STYLE_PRESETS,
  VIDEO_MODELS,
  VOICE_LANGUAGES,
  resolutionsForModel,
} from "../constants";

const props = defineProps({
  // 有值时表示「打开这条历史会话」：把它接回 store 当成当前会话（像 DSH 一样），
  // 页面就是正常的 Agent 对话，输入框和各阶段卡片都能接着用。
  historyId: { type: String, default: "" },
});

const message = useMessage();
const router = useRouter();

/* ────────────────────────── 会话状态 ────────────────────────── */
// messages / draft / inputText / sending / 当前模型都在 stores/agentSession.js。
const creating = ref(false);

/* ────────────────────────── 打开历史会话（继续聊） ────────────────────────── */
// /sessions/:id 不是「只读回看」，而是把这条会话接回 store 当成当前会话，
// 然后就是一个普通的 Agent 页面：下面的输入框、各阶段卡片都能接着用。
// 换会话前先把当前这条落库，避免刚说的一半丢在防抖窗口里。
const resuming = ref(false);
const resumeError = ref("");

async function resumeSession(id) {
  if (!id) return;
  if (sessionId.value === id && started.value) {
    // 已经是当前会话：只把视图滚到最新一条
    nextTick(() => settleScroll());
    return;
  }
  resuming.value = true;
  resumeError.value = "";
  let loaded = false;
  try {
    const data = await getAgentSession(id);
    loadSessionSnapshot(data);
    loaded = true;
  } catch (e) {
    if (e.status === 401) {
      clearSession();
      router.replace(`/login?redirect=/sessions/${id}`);
      return;
    }
    resumeError.value = e.message || "会话加载失败";
  } finally {
    resuming.value = false;
  }
  if (!loaded) return;
  nextTick(() => {
    settleScroll();
    // step 1（只在整理参数）可以直接接着打字；进入项目模式后靠上方卡片推进
    if (step.value < 2) document.querySelector(".composer-input textarea")?.focus();
  });
  // 快照里缺的那张卡（例如只存到 step 4 但没存文案卡）在这里补拉，和刷新恢复同一套逻辑
  if (step.value >= 2) {
    resumeReferencesIfNeeded();
    resumeMediaIfNeeded();
  }
}

watch(
  () => props.historyId,
  (id) => {
    if (id) resumeSession(id);
  },
  { immediate: true },
);

/* ────────────────────────── 字段元数据 ────────────────────────── */
const FIELD_LABELS = {
  city: "城市",
  location: "地点",
  scene_type: "场景类型",
  theme: "主题",
  audience: "目标人群",
  style: "风格",
  duration_s: "时长(秒)",
  aspect_ratio: "画幅",
  resolution: "分辨率",
  video_model: "视频模型",
  description: "补充说明",
  mode: "创作模式",
  language: "配音语种",
};
const FIELD_ORDER = [
  "city",
  "location",
  "scene_type",
  "theme",
  "audience",
  "style",
  "duration_s",
  "aspect_ratio",
  "resolution",
  "video_model",
  "mode",
  "language",
  "description",
];
const REQUIRED_FIELDS = ["city", "location", "scene_type", "theme"];

const SELECT_OPTIONS = {
  scene_type: SCENE_TYPES.map((s) => s.value),
  aspect_ratio: ASPECT_RATIOS,
  resolution: RESOLUTIONS,
  video_model: VIDEO_MODELS.map((m) => ({ label: `Seedance ${m.replace("seedance-", "")}`, value: m })),
  mode: [
    { label: "视频 + AI 配音", value: "story" },
    { label: "仅视频", value: "quick" },
  ],
  language: VOICE_LANGUAGES,
  audience: AUDIENCE_PRESETS,
  style: STYLE_PRESETS,
};
const CREATABLE_FIELDS = new Set(["language", "audience", "style"]);

// 分辨率选项跟随所选视频模型：fast 版最高 720p，选 1080p 会被接口 400 拒绝。
const selectOptions = (key, fields) => {
  if (key === "resolution") {
    // 编辑态优先用草稿里刚选的模型，避免「先选 2.0 再选 1080p」这种无效组合
    const model = fields?.video_model || "seedance-2.5";
    return resolutionsForModel(model).map((v) => ({ label: v, value: v }));
  }
  return (SELECT_OPTIONS[key] || []).map((item) =>
    typeof item === "string" ? { label: item, value: item } : item,
  );
};

// 切换视频模型时，把已经不合法的分辨率一起下调（2.5→2.0 时 1080p 不可用）
function onPickVideoModel(m, value) {
  if (!m?.editBuf) return;
  m.editBuf.video_model = value;
  const allowed = resolutionsForModel(value);
  if (!allowed.includes(m.editBuf.resolution)) {
    m.editBuf.resolution = allowed[allowed.length - 1];
  }
}

const hasSelect = (key) => Boolean(SELECT_OPTIONS[key]);
const isMissing = (key, fields) =>
  REQUIRED_FIELDS.includes(key) && !String(fields?.[key] ?? "").trim();

function displayValue(key, value) {
  if (value === undefined || value === null || value === "") return "—";
  if (key === "mode") return value === "quick" ? "仅视频" : "视频 + AI 配音";
  if (key === "video_model") return String(value).replace("seedance-", "Seedance ");
  if (key === "resolution") return String(value);
  return String(value);
}

const TOOL_LABELS = {
  kb_search: "检索文旅知识库",
  // 本地知识库只覆盖十几个地标，查不到时 agent 会联网核实
  web_search: "联网检索",
  ask_user: "向你确认信息",
  complete_brief: "整理创作参数",
  // 项目模式（/agent/chat 编排者）的工具
  read_state: "读取项目状态",
  edit_plan: "修改内容骨架",
  edit_copywriting: "修改旁白文案",
  edit_storyboard: "修改分镜",
  edit_media: "修改音色配乐",
  rollback_to: "回退到之前的阶段",
  search_references: "重新检索参考图",
  rebuild_storyboard: "重新拆分镜",
  generate_segments: "生成镜头",
  compose_video: "合成成片",
  advance: "推进下一步",
};

/* ────────────────────────── 首屏（DSH 式空态） ────────────────────────── */
// started 来自 store：没有用户消息时展示居中引导页，发出第一条后切换为正常会话流。
const SUGGESTS = [
  "给杭州西湖做一个国庆宣传片，30 秒竖屏",
  "宁波象山影视城 亲子游一日 Vlog",
  "绍兴黄酒非遗技艺，面向年轻人的种草视频",
  "乌镇夜游，国风古韵风格，60 秒",
];

function useSuggest(text) {
  inputText.value = text;
  nextTick(() => {
    autoGrow();
    document.querySelector(".composer-input textarea")?.focus();
  });
}

/* ────────────────────────── 模型选择 ────────────────────────── */
// 编排 Agent 模型固定为后端 agent provider（Ark deepseek-v4-pro），这里只做展示；
// 视频生成模型已移到阶段①的「创作参数」卡里选。
const AGENT_MODEL_LABEL = "DeepSeek V4 Pro";

function closeViewerOnEsc(e) {
  if (e.key !== "Escape") return;
  // 大图预览在最上层：Esc 关掉它
  if (viewerImage.value) closeViewer();
}

onMounted(() => {
  document.addEventListener("keydown", closeViewerOnEsc);
});
onBeforeUnmount(() => {
  document.removeEventListener("keydown", closeViewerOnEsc);
});

/* ────────────────────────── 发送 ────────────────────────── */
const listRef = ref(null);
const stickToBottom = ref(true);

function onScroll() {
  const el = listRef.value;
  if (!el) return;
  stickToBottom.value = el.scrollHeight - el.scrollTop - el.clientHeight < 80;
}

function scrollToBottom(force = false) {
  nextTick(() => {
    const el = listRef.value;
    if (!el) return;
    if (force || stickToBottom.value) el.scrollTop = el.scrollHeight;
  });
}

// 输入框回车/点击发送：滚动贴底后交给 store 的流式请求。
// 请求挂在组件外面跑，所以切到工作台再回来，回复不会中断也不会丢。
function send(text) {
  stickToBottom.value = true;
  scrollToBottom(true);
  if (projectId.value) sendAgentMessage(text);
  else sendMessage(text);
}

// 流式增量来自 store，用深度监听驱动自动贴底（用户往上翻时 stickToBottom 会关掉）。
watch(messages, () => scrollToBottom(), { deep: true, flush: "post" });
// 打开/切换历史会话后贴到最底：应该停在「上次聊到哪」。
// 图片/视频是懒加载的，载入后才撑开高度，所以分几拍滚，否则会停在半路。
let settleScrollTimers = [];
function settleScroll() {
  for (const timer of settleScrollTimers) clearTimeout(timer);
  settleScrollTimers = [0, 200, 600, 1200].map((delay) =>
    setTimeout(() => scrollToBottom(true), delay),
  );
}
// 进入下一阶段（骨架已确认 / 新会话）时收起展开中的风格字段，避免新卡片的框默认就是展开态
watch(step, () => {
  styleEditing.value = "";
  stopPreview();
});

/* ────────────────────────── 思考块展示 ────────────────────────── */
function thinkingSummary(block) {
  const text = (block.text || "").replace(/\*\*/g, "").trim();
  if (!text) return block.running ? "正在分析需求…" : "已完成思考";
  const lines = text
    .split(/\n+/)
    .map((s) => s.trim())
    .filter(Boolean);
  return block.running ? lines[lines.length - 1] : lines[0];
}

function toggleBlock(block) {
  block.open = !block.open;
}

/* ────────────────────────── 阶段行秒数（本地计时） ────────────────────────── */
// 后端只给 started_at，秒数由前端每秒自增。原因：后端的 progress 事件是按
// 心跳发的，一旦事件循环被同步调用占住，事件就会几十秒才来一条，界面上的
// 「已 N 秒」就会从 32 直接跳到 65 —— 看起来像卡死/算错。本地计时永远是 1 秒一跳。
const nowTick = ref(Date.now());
let tickTimer = null;
const hasRunningPhase = computed(() =>
  messages.value.some(
    (m) =>
      m.role === "assistant" &&
      (m.blocks || []).some((b) => b.kind === "phase" && b.running),
  ),
);
// 只在有阶段在跑的时候开定时器：不跑的时候不空转、不触发多余重渲染
watch(
  hasRunningPhase,
  (running) => {
    if (running && !tickTimer) {
      tickTimer = setInterval(() => {
        nowTick.value = Date.now();
      }, 1000);
    } else if (!running && tickTimer) {
      clearInterval(tickTimer);
      tickTimer = null;
    }
  },
  { immediate: true },
);

function phaseSeconds(block) {
  if (!block.startedAt) return 0;
  return Math.max(0, Math.floor((nowTick.value - block.startedAt) / 1000));
}

// 明细 + 秒数；旧版本会话里进度文案自带「（已 N 秒）」且没有 startedAt，原样显示。
function phaseProgressText(block) {
  const parts = [];
  if (block.progress) parts.push(block.progress);
  if (block.running && block.startedAt) parts.push(`已 ${phaseSeconds(block)} 秒`);
  return parts.join(" · ");
}

/* ────────────────────────── 阶段②：内容骨架 ────────────────────────── */
const SHOT_SIZE_OPTIONS = ["大远景", "全景", "中景", "近景", "特写"].map((v) => ({
  label: v,
  value: v,
}));
const TIME_OF_DAY_OPTIONS = ["清晨", "上午", "午后", "黄昏", "入夜"].map((v) => ({
  label: v,
  value: v,
}));
// 全片视觉风格的两个长文本字段：默认单行，点开才展开编辑（见 .style-preview）
const STYLE_FIELDS = [
  {
    key: "tone",
    label: "色调质感",
    placeholder: "例如：夜色靛蓝 + 灯火暖橘，饱和度克制",
  },
  {
    key: "people",
    label: "人物处理",
    placeholder: "例如：人物作环境一部分，以背影 / 剪影为主",
  },
];
const styleEditing = ref("");

// 点单行预览 → 展开成 textarea 并聚焦，光标直接落在输入框里
function beginStyleEdit(m, key) {
  if (m.plan?.locked) return;
  styleEditing.value = key;
  nextTick(() => {
    document.querySelector(`.style-item[data-key="${key}"] .n-input__textarea-el`)?.focus();
  });
}

function canConfirmPlan(m) {
  return !sending.value && !m.plan?.locked && !m.running;
}

// 每个卡片的加载态只认「自己那一步」：别的步骤在跑时，已经做完的按钮保持「已确认」，
// 不能因为全局 sending 而重新转起来（否则看起来像上一步被重做了）。
const busyWith = (action) => sending.value && pendingAction.value === action;

// 大纲分段时长的小步进：和输入框的 1–60 秒限位保持一致，避免按出 0 或 61
function bumpDuration(item, delta, min = 1, max = 60) {
  const next = Math.round(Number(item.duration_s) || 0) + delta;
  item.duration_s = Math.min(max, Math.max(min, next));
}

/* ────────────────────────── 阶段③：选图 ────────────────────────── */
function selectRef(m, shot, candidate) {
  if (!m.selection) m.selection = {};
  m.selection[shot.shot_index] = candidate.candidate_id;
}

/* ── 点击放大：缩略图 → 全屏观片灯箱 ──
   这一步单击是「选图」，所以放大留了两个入口：
   1) 每张图右下角的放大镜按钮（没选中的图也能看）；
   2) 已选中的图再点一次、参考图确认（locked）后点图——直接看大图。 */
const viewerImage = ref(null); // { url, title, line, shotNo }
const viewerFailed = ref(false);
const viewerCloseRef = ref(null);
let viewerReturnFocus = null;
let viewerPrevOverflow = "";

function openViewer(group, candidate) {
  if (!candidate?.image_url) return;
  viewerFailed.value = false;
  viewerReturnFocus =
    document.activeElement instanceof HTMLElement ? document.activeElement : null;
  viewerImage.value = {
    url: candidate.image_url,
    title: candidate.title || "实景参考图",
    line: group?.line || "",
    shotNo: group?.shot_index ?? "",
  };
}

function closeViewer() {
  viewerImage.value = null;
}

function onRefThumbClick(m, group, candidate) {
  const selected = m.selection?.[group.shot_index] === candidate.candidate_id;
  if (m.references?.locked || selected) {
    openViewer(group, candidate);
    return;
  }
  selectRef(m, group, candidate);
}

// 缩略图的 title：说清楚这一下是「选中」还是「看大图」，避免和选图混淆；
// 素材库召回的图 / 自己上传的图额外标出来源，和网上检索的图区分开。
function refThumbHint(m, group, candidate) {
  const name = candidate.title || "实景参考图";
  const source =
    candidate.provider === "rag_library"
      ? "我的素材库"
      : candidate.provider === "user"
        ? "我上传的图"
        : "";
  const prefix = source ? `[${source}] ${name}` : name;
  if (m.references?.locked) return `${prefix} · 点击查看大图`;
  if (m.selection?.[group.shot_index] === candidate.candidate_id) {
    return `${prefix} · 已选，点击查看大图`;
  }
  return `${prefix} · 点击选中，右下角放大查看`;
}

// 打开时锁住页面滚动、把焦点交给关闭按钮；关闭时原样还回去
watch(viewerImage, (image) => {
  if (typeof document === "undefined") return;
  if (image) {
    viewerPrevOverflow = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    nextTick(() => viewerCloseRef.value?.focus());
    return;
  }
  document.body.style.overflow = viewerPrevOverflow;
  if (viewerReturnFocus && document.contains(viewerReturnFocus)) {
    viewerReturnFocus.focus?.();
  }
  viewerReturnFocus = null;
});

function selectedCount(m) {
  return Object.values(m.selection || {}).filter(Boolean).length;
}

function canConfirmRefs(m) {
  return (
    !sending.value &&
    !m.references?.locked &&
    !m._stale &&
    selectedCount(m) > 0 &&
    !m.running
  );
}

// 有镜头一张候选图都没有：选图卡上要能直接补搜，而不是只能上传自己的图。
function hasMissingCandidates(m) {
  return (m.references?.shots || []).some(
    (g) => !(g.candidates || []).length,
  );
}

// 卡片里是否混有素材库召回的图：有就显示一行来源说明，让角标有解释
function hasLibraryCandidate(m) {
  return (m.references?.shots || []).some((g) =>
    (g.candidates || []).some((c) => c.provider === "rag_library"),
  );
}

/* ── 手动上传自己的参考图 ──
   候选图来自千帆检索（+ 素材库 RAG 召回），但真实景点照片经常还是用户自己拍的最准，
   所以每个镜头都留一个「上传我的图」入口，和工作台 ReferenceSelectView 走同一个
   /reference-uploads 接口：后端按镜头登记成 provider=user 的候选，确认时一起做 VLM 分析。
   上传成功后直接追加到本镜头候选里并选中，不用整卡重拉（否则会丢掉未确认的手动改选）。 */
const refUploadInput = ref(null);
const refUploadTarget = ref(null); // { m, shotIndex }
const refUploadingShot = ref(null); // 正在上传的镜头 shot_index，null = 空闲
const MAX_REF_UPLOAD_BYTES = 12 * 1024 * 1024;

function triggerRefUpload(m, group) {
  if (!m?.references || m.references.locked || m._stale) return;
  if (sending.value || refUploadingShot.value !== null) return;
  refUploadTarget.value = { m, shotIndex: group.shot_index };
  refUploadInput.value?.click();
}

async function onRefUploadPicked(event) {
  const file = Array.from(event.target.files || [])[0];
  event.target.value = "";
  const target = refUploadTarget.value;
  refUploadTarget.value = null;
  if (!file || !target || !projectId.value) return;
  // 有些系统给的 file.type 是空串，这种情况交给后端按图片内容校验，不一刀切拒掉
  if (file.type && !/^image\//.test(file.type)) {
    message.warning("请选择图片文件（JPG / PNG / WEBP）");
    return;
  }
  if (file.size > MAX_REF_UPLOAD_BYTES) {
    message.warning("参考图不能超过 12MB，请先压缩或裁剪");
    return;
  }
  const { m, shotIndex } = target;
  refUploadingShot.value = shotIndex;
  try {
    const res = await addReferenceSource(projectId.value, { file, shotIndex });
    const candidate = res?.candidate;
    if (!candidate?.candidate_id) {
      throw new Error("图片已上传，但没拿到候选图，请刷新页面后再确认");
    }
    // 同一张图会命中内容寻址（candidate_id 相同），后端只认第一次的镜头绑定。
    // 拿回来的绑定不是这次点的镜头时要说清楚，不能默默塞进这一组、让确认数和实际不一致。
    if (
      candidate.shot_index != null &&
      Number(candidate.shot_index) !== Number(shotIndex)
    ) {
      message.warning(
        `这张图已经绑在镜头 ${candidate.shot_index} 上了；一张图只能给一个镜头用，请换一张`,
      );
      return;
    }
    const group = (m.references?.shots || []).find(
      (g) => g.shot_index === shotIndex,
    );
    if (group) {
      // 同一张图重复上传会命中内容寻址、candidate_id 相同：只选中，不重复插卡
      if (!group.candidates.some((c) => c.candidate_id === candidate.candidate_id)) {
        group.candidates.push({
          candidate_id: candidate.candidate_id,
          // 上传图已落盘，优先用它自己那份静态 URL（和 _group_candidates 口径一致）
          image_url: candidate.cached_url || candidate.image_url || res.url,
          title: candidate.title || "我上传的图",
          source_page_url: candidate.source_page_url || "",
          provider: "user",
        });
        m.references.total = (m.references.total || 0) + 1;
      }
      if (!m.selection) m.selection = {};
      m.selection[shotIndex] = candidate.candidate_id;
    }
    message.success(`镜头 ${shotIndex} 已加上你上传的图，并自动选中`);
  } catch (e) {
    message.error(e.message || "上传参考图失败");
  } finally {
    refUploadingShot.value = null;
  }
}

/* ────────────────────────── 阶段④：文案 ────────────────────────── */
function canConfirmCopywriting(m) {
  return !sending.value && !m.copywriting?.locked && !m.running && (m.copywriting?.text || "").trim();
}

// 对齐工作台「返回修改方案」：把已确认的文案解锁，允许回退改文案。
// 重新确认文案会走原 confirmCopywriting 流程，作废下游分镜与已生成镜头。
async function reopenCopywriting(m) {
  if (sending.value || !projectId.value || !m?.copywriting) return;
  try {
    await reopenPlan(projectId.value);
    m.copywriting.locked = false;
    step.value = 4;
    message.info("已返回修改文案；重新确认后，后续分镜与已生成镜头会作废并重做");
  } catch (e) {
    message.error(e.message || "返回修改文案失败（可能仍有镜头在生成中）");
  }
}

/* ────────────────────────── 阶段⑤：分镜 ────────────────────────── */
function canConfirmStoryboard(m) {
  return !sending.value && !m.storyboard?.locked && !m.running;
}

// 把后端项目里的分镜（scenes → shot_list）还原成 agent 分镜卡的 shots 结构。
function storyboardFromProject(project) {
  const shots = [];
  for (const scene of project?.storyboard?.scenes || []) {
    for (const shot of scene.shot_list || []) {
      shots.push({
        shot_id: shot.shot_id,
        duration_s: shot.duration_s || 0,
        narration: shot.narration || "",
        prompt: shot.prompt || "",
        shot_size: shot.shot_size || "",
        subject: shot.subject || "",
        camera: { ...(shot.camera || {}) },
      });
    }
  }
  return { theme: project?.storyboard?.theme || "", shots };
}

// 对齐工作台「重新规划分镜」：让模型按文案重新拆一版分镜（作废旧镜头与成片）。
async function replanStoryboard(m) {
  if (sending.value || !projectId.value || !m?.storyboard) return;
  try {
    await createStoryboard(projectId.value, null, true);
    message.info("正在重新规划分镜…");
    for (let i = 0; i < 120; i++) {
      await new Promise((resolve) => setTimeout(resolve, 2500));
      const project = await getProject(projectId.value);
      if (project.status === "failed") {
        message.error(project.message || "重新规划分镜失败");
        return;
      }
      if (
        project.status === "waiting_storyboard_confirm" &&
        (project.storyboard?.scenes || []).length
      ) {
        m.storyboard = { ...storyboardFromProject(project), locked: false };
        step.value = 5;
        message.success("分镜已重新规划，请检查后确认（旧镜头与成片已作废）");
        return;
      }
    }
    message.warning("重新规划分镜耗时较长，请稍后刷新页面查看");
  } catch (e) {
    message.error(e.message || "重新规划分镜失败");
  }
}

/* ────────────────────────── 阶段⑥：音色配乐 ────────────────────────── */
function canConfirmMedia(m) {
  return !sending.value && !m.running && !!m.media && !!m.media._voice_id;
}

/* ── 试听 ── */
// 一个页面只保留一个播放器：点下一条会自动停掉上一条，切页/进下一步也会停。
const previewing = ref("");
let previewAudio = null;

function previewHandle() {
  if (!previewAudio) {
    previewAudio = new Audio();
    previewAudio.preload = "none";
    previewAudio.addEventListener("ended", () => {
      previewing.value = "";
    });
    previewAudio.addEventListener("error", () => {
      if (!previewing.value) return;
      previewing.value = "";
      message.warning("这条音频加载失败，素材可能不可用");
    });
  }
  return previewAudio;
}

async function togglePreview(key, url) {
  if (!url) return message.warning("这条素材没有可试听的音频");
  const audio = previewHandle();
  if (previewing.value === key) {
    audio.pause();
    previewing.value = "";
    return;
  }
  audio.pause();
  previewing.value = key;
  audio.src = url;
  try {
    await audio.play();
  } catch (e) {
    if (e?.name === "AbortError") return;
    previewing.value = "";
    message.warning("试听失败，请检查网络或素材是否可用");
  }
}

function stopPreview() {
  if (previewAudio) previewAudio.pause();
  previewing.value = "";
}

/* ── 选择 / 候选 / 上传 ── */
function shownVoices(m) {
  return m.media._voice_tab === "mine"
    ? m.media.library_voices || []
    : m.media.voices || [];
}

function switchVoiceTab(m, tab) {
  setVoiceTab(m, tab);
}

function findVoice(m, voiceId) {
  const media = m.media;
  const known = [...(media.voices || []), ...(media.library_voices || [])].find(
    (v) => v.voice_id === voiceId,
  );
  if (known) return known;
  const candidate = (media.voice_candidates || []).find(
    (c) => c.result?.voice_id === voiceId,
  );
  if (candidate?.result) return candidate.result;
  if (media.current_voice?.voice_id === voiceId) return media.current_voice;
  return null;
}

function selectedVoiceLabel(m) {
  if (!m.media._voice_id) return "未选择";
  return findVoice(m, m.media._voice_id)?.name || "自定义音色";
}

function selectedVoiceDescription(m) {
  return findVoice(m, m.media._voice_id)?.description || "";
}

function pickVoice(m, voiceId) {
  selectMediaVoice(m, voiceId);
}

function pickBgm(m, id) {
  m.media._bgm_id = id;
  m.media._explicit_none = false;
}
function selectNoBgm(m) {
  m.media._explicit_none = true;
  m.media._bgm_id = "";
}
function bgmLabel(m) {
  if (m.media._explicit_none) return "无 BGM";
  return m.media.bgm.find((b) => b.bgm_id === m.media._bgm_id)?.title || "未选择";
}

function candidatesFor(m) {
  // 最新候选排最前：刚生成的样本不用滚到列表底部找
  return [...(m.media.voice_candidates || [])].reverse();
}
function anyCandidateGenerating(m) {
  return (m.media.voice_candidates || []).some((c) => c.status === "generating");
}
function candidateTitle(candidate) {
  return candidate.result?.name || candidate.name || candidate.description || "自定义音色";
}

// 后端新版本已经会返回中文提示；这里再兜一层，旧任务/旧后端也能把 Seedance
// 的英文策略报错翻译成用户能照做的说明，不把 RuntimeError 原样糊到界面上。
function candidateErrorText(candidate) {
  const raw = candidate.error || candidate.message || "生成失败";
  if (/PolicyViolation|SensitiveContent|copyright|版权|敏感/i.test(raw)) {
    return "Seedance 因内容/版权策略拒绝了这条音色样本。描述涉及未成年人、名人或影视/动漫角色声线、受版权保护的声音时容易触发，请改成成年人的原创音色描述后重新生成。";
  }
  if (/Timeout|超时/.test(raw)) return "音色样本生成超时，请稍后重新生成。";
  if (/NetworkError|网络/.test(raw)) return "查询音色任务时网络异常，请稍后重新生成。";
  return raw.replace(/^RuntimeError:\s*/, "");
}

// 生成前提示高风险描述：不拦用户，但先说明可能被 Seedance 拒绝的原因。
function customVoiceHint(m) {
  const text = String(m.media._custom_description || "");
  if (!text.trim()) return "";
  if (/小女孩|小男孩|儿童|童声|幼童|宝宝|萝莉|正太|未成年|学生妹|婴儿/.test(text)) {
    return "描述涉及未成年人声线，Seedance 可能按内容策略拒绝；建议改成成年人的音色描述。";
  }
  if (/明星|名人|演员|歌手|网红|动漫|角色|模仿|克隆|配音演员/.test(text)) {
    return "描述涉及名人或影视/动漫角色，可能触发版权策略；请改成原创音色描述。";
  }
  return "";
}

async function requestCustomVoice(m) {
  try {
    const res = await generateCustomVoice(m);
    if (res) message.info("Seedance 正在生成试听样本，约 1–2 分钟，完成后可试听并选用");
  } catch (e) {
    message.error(e.message || "自定义音色生成失败");
  }
}

function pickCandidate(m, candidate) {
  if (useVoiceCandidate(m, candidate)) {
    message.success(`已选用「${candidateTitle(candidate)}」，确认后用于全部镜头`);
  }
}

// 隐藏的 file input 放在页面根部（不是每张卡里）：ref 只指向唯一元素
const voiceFileInput = ref(null);
let pendingVoiceMedia = null;
function pickOwnVoice(m) {
  pendingVoiceMedia = m;
  voiceFileInput.value?.click();
}
async function onOwnVoicePicked(event) {
  const file = Array.from(event.target.files || [])[0];
  event.target.value = "";
  const target = pendingVoiceMedia;
  pendingVoiceMedia = null;
  if (!file || !target) return;
  try {
    const voice = await uploadOwnVoice(target, file);
    if (voice) message.success(`「${voice.name}」已上传并选用`);
  } catch (e) {
    message.error(e.message || "音色上传失败");
  }
}

async function confirmMediaAndGenerate(m) {
  stopPreview();
  await confirmMedia(m);
}

/* ── 镜头生成结果：失败原因 + 单镜头重试 / 换参考图 ── */
const segmentBusy = ref("");
const segmentProgress = ref("");
const segmentRefInput = ref(null);
let pendingSegmentRef = null;

function segmentStatusLabel(status) {
  return {
    completed: "已生成",
    failed: "生成失败",
    stale: "需重新生成",
    generating: "生成中",
    pending: "待生成",
  }[status] || status;
}

// 不同失败类型对应不同动作：文本策略要改描述，图片策略才需要换参考图。
function segmentFailureKind(item) {
  const raw = item.error || "";
  if (/InputTextSensitiveContentDetected|input text.*sensitive/i.test(raw)) return "text";
  if (/InputImageSensitiveContentDetected|input image.*sensitive|PrivacyInformation/i.test(raw)) {
    return "image";
  }
  if (/OutputVideoSensitiveContentDetected|output video.*copyright/i.test(raw)) return "video";
  return "other";
}

// Seedance 的原始报错是英文 + JSON；这里只翻译最常见、可操作的几类，
// 其余仍保留原文（去 RuntimeError 前缀），方便贴给后端排查。
function segmentErrorText(item) {
  const raw = item.error || "";
  // 参数类失败：分辨率超出模型能力（fast 版最高 720p），直接把原因和改法说清楚
  if (/resolution.*not valid for model|InvalidParameter/i.test(raw) && /resolution/i.test(raw)) {
    return "当前视频模型不支持这个分辨率（Seedance 2.0-fast 最高只到 720p）。把项目分辨率改成 720p 后重新生成，或在 experiments/config.json 把视频模型换回标准版/2.5 版即可支持 1080p。";
  }
  const kind = segmentFailureKind(item);
  if (kind === "text") {
    return "这个镜头的画面描述/旁白被 Seedance 判定为敏感文本。请修改该镜头的描述，去掉旗帜、政治符号、真实人物身份、未成年人等容易触发的表述后重试。";
  }
  if (kind === "image") {
    return "这个镜头的参考图被 Seedance 判定为敏感内容（可能含真人或隐私信息）。换一张实景图后重新生成即可。";
  }
  if (kind === "video") {
    return "生成画面命中内容/版权策略，建议调整画面描述或更换参考图后重试。";
  }
  // 账号级暂停：不是并发抖动，重试一定失败，必须去控制台处理
  if (/has been paused|Safe Experience Mode|set usage limit|安全体验模式/i.test(raw)) {
    return "Seedance 账号的模型已被暂停（通常是「安全体验模式」用量打满）。请到火山方舟控制台的模型激活页提额或关闭安全体验模式后再重试；在此之前重复点击「重新生成」不会成功。";
  }
  if (/SetLimitExceeded|quota|exceed.*limit/i.test(raw)) {
    return "Seedance 并发或额度受限，稍等几秒再重试（批量生成时我们已自动拉开提交间隔）。";
  }
  return raw.replace(/^RuntimeError:\s*/, "") || "生成失败，可重新生成此镜头。";
}

function segmentCount(m, status) {
  return (m.segmentResults || []).filter((item) => item.status === status).length;
}

async function watchSegmentResults(m) {
  let failures = 0;
  for (let i = 0; i < 360; i++) {
    await new Promise((resolve) => setTimeout(resolve, 2500));
    let project;
    try {
      project = await getProject(projectId.value);
      failures = 0;
    } catch (e) {
      if (++failures >= 5) throw e;
      continue;
    }
    m.segmentResults = segmentResultsFromProject(project);
    m.segmentCounts = {
      completed: segmentCount(m, "completed"),
      failed: segmentCount(m, "failed"),
    };
    const active = project.active_segment_ids || [];
    if (!active.length) {
      if (m.segmentResults.every((item) => item.status === "completed")) {
        m.renderReady = true;
        if (step.value < 7) step.value = 7;
      }
      return;
    }
    segmentProgress.value = `正在生成镜头（剩余 ${active.length} 条）…`;
  }
  message.warning("生成时间较长，请刷新页面查看最新结果");
}

async function retrySegment(m, item) {
  if (segmentBusy.value || sending.value) return;
  segmentBusy.value = item.segment_id;
  segmentProgress.value = `正在重新生成镜头 ${item.shot_ids?.join(" / ") || ""}…`;
  try {
    await generateSegments(projectId.value, [item.segment_id]);
    await watchSegmentResults(m);
  } catch (e) {
    message.error(e.message || "重新生成镜头失败");
  } finally {
    segmentBusy.value = "";
    segmentProgress.value = "";
  }
}

function pickSegmentReference(m, item) {
  if (!item.shot_ids?.length) return message.warning("这个镜头没有可更换的参考图");
  pendingSegmentRef = { m, segmentId: item.segment_id, shotId: item.shot_ids[0] };
  segmentRefInput.value?.click();
}

/* 更换镜头参考图有两个独立入口：
   1) 本机上传：选电脑里的图片（pickSegmentReference → 隐藏 file input）；
   2) 素材库选图：从平台已保存的图片素材库挑一张（弹窗 → 后端复制成项目参考图）。
   两条路径只替换参考图并作废该镜头所在 Segment，**不会自动重新生成**：
   结果卡里先展示新参考图，等用户确认（可能还要改旁白/提示词）后手动点「重新生成」。 */
const refLibraryOpen = ref(false);
const refLibraryTarget = ref(null); // { m, segmentId, shotId }
const refLibraryApplying = ref(""); // 正在应用的素材库图片 id

// 换图后刷新结果卡：展示新参考图、状态变「需重新生成」，不触发视频生成。
async function refreshAfterReferenceChange(m, notice) {
  if (projectId.value) {
    try {
      const project = await getProject(projectId.value);
      m.segmentResults = segmentResultsFromProject(project);
      m.segmentCounts = {
        completed: m.segmentResults.filter((it) => it.status === "completed").length,
        failed: m.segmentResults.filter((it) => it.status === "failed").length,
      };
      // 参考图变了，旧成片不再是当前素材合成出来的，先收起「合成最终成片」入口
      m.renderReady = false;
    } catch {
      /* 结果卡刷新失败不影响换图本身：用户刷新页面也能看到新参考图 */
    }
  }
  message.success(`${notice}，确认无误后点「重新生成」`);
}

function openSegmentRefLibrary(m, item) {
  if (!item.shot_ids?.length) return message.warning("这个镜头没有可更换的参考图");
  if (segmentBusy.value || sending.value) return;
  refLibraryTarget.value = {
    m,
    segmentId: item.segment_id,
    shotId: item.shot_ids[0],
  };
  refLibraryOpen.value = true;
}

async function applySegmentRefFromLibrary(img) {
  const target = refLibraryTarget.value;
  if (!target || !img?.id || refLibraryApplying.value) return;
  refLibraryApplying.value = img.id;
  segmentBusy.value = target.segmentId;
  segmentProgress.value = "正在应用素材库参考图…";
  try {
    await setShotReferenceFromLibrary(projectId.value, target.shotId, img.id);
    refLibraryOpen.value = false;
    await refreshAfterReferenceChange(target.m, "已从素材库更换参考图");
  } catch (e) {
    message.error(e.message || "从素材库更换参考图失败");
  } finally {
    refLibraryApplying.value = "";
    segmentBusy.value = "";
    segmentProgress.value = "";
  }
}

/* ── 镜头产出后的再编辑：改旁白/提示词/时长 → 保存 → 重新生成 ──
   对齐原工作台的「编辑镜头 → updateShot → 单镜头重新生成」闭环；
   时长变化会重排全片时间线，此时按后端返回的 invalidated_segment_ids 全量重生成。 */
function startSegmentEdit(item) {
  item._editing = true;
  item._editNarration = item.narration || "";
  item._editPrompt = item.prompt || "";
  item._editDuration = Math.round((item.duration_ms || 0) / 1000);
}

function cancelSegmentEdit(item) {
  item._editing = false;
}

async function saveSegmentEdit(m, item) {
  const shotId = item.shot_ids?.[0];
  if (!shotId) return message.warning("这个镜头没有可编辑的 Shot，请重新生成分镜");
  const prompt = String(item._editPrompt || "").trim();
  if (!prompt) return message.warning("镜头提示词不能为空");
  const narration = String(item._editNarration || "").trim();
  const patch = { prompt, narration };
  const duration = Number(item._editDuration);
  const prevDuration = Math.round((item.duration_ms || 0) / 1000);
  if (Number.isFinite(duration) && duration > 0 && duration !== prevDuration) {
    patch.duration_s = duration;
  }
  segmentBusy.value = item.segment_id;
  segmentProgress.value = "正在保存修改…";
  try {
    // 先写回分镜（后端会把该镜头所在 Segment 标 stale、作废旧成片；时长变化则重排全片）
    const res = await updateShot(projectId.value, shotId, patch);
    // 同步本会话里的分镜卡，避免编辑后结果卡和分镜卡对不上
    const shot = (m.storyboard?.shots || []).find((s) => s.shot_id === shotId);
    if (shot) {
      shot.prompt = prompt;
      shot.narration = narration;
      if (patch.duration_s) shot.duration_s = patch.duration_s;
    }
    item.prompt = prompt;
    item.narration = narration;
    if (patch.duration_s) item.duration_ms = patch.duration_s * 1000;
    item._editing = false;
    message.success("镜头已修改，正在重新生成…");
    const invalidated = (res && res.invalidated_segment_ids) || [];
    const segmentIds = patch.duration_s && invalidated.length
      ? invalidated
      : [item.segment_id];
    segmentProgress.value = `正在重新生成镜头 ${item.shot_ids?.join(" / ") || ""}…`;
    await generateSegments(projectId.value, segmentIds);
    await watchSegmentResults(m);
  } catch (e) {
    message.error(e.message || "保存并重新生成失败");
  } finally {
    segmentBusy.value = "";
    segmentProgress.value = "";
  }
}

async function onSegmentRefPicked(event) {
  const file = Array.from(event.target.files || [])[0];
  event.target.value = "";
  const pending = pendingSegmentRef;
  pendingSegmentRef = null;
  if (!file || !pending) return;
  if (file.size > 12 * 1024 * 1024) {
    return message.warning("参考图不能超过 12MB，请先压缩或裁剪");
  }
  segmentBusy.value = pending.segmentId;
  segmentProgress.value = "正在分析新参考图…";
  try {
    await uploadShotReference(projectId.value, pending.shotId, file);
    // 只换图、不自动生成：先把新参考图展示在卡里，用户确认后再点「重新生成」
    await refreshAfterReferenceChange(pending.m, "参考图已更新");
  } catch (e) {
    message.error(e.message || "更换参考图失败");
  } finally {
    segmentBusy.value = "";
    segmentProgress.value = "";
  }
}

/* ────────────────────────── 阶段⑦：成片 ────────────────────────── */
function canRender() {
  return !sending.value && step.value === 7;
}

// 混音：对齐工作台「成片后调节原声轨/配乐轨音量再合成」（mixRender）。
const mixBusy = ref(false);
const mixVideoGain = ref(0);
const mixBgmGain = ref(0);

function syncMixGains() {
  const fv = [...messages.value]
    .reverse()
    .find((x) => x.role === "assistant" && x.finalVideo)?.finalVideo;
  if (fv?.bgm_mix) {
    mixVideoGain.value = Number(fv.bgm_mix.video_gain_db) || 0;
    mixBgmGain.value = Number(fv.bgm_mix.bgm_gain_db) || 0;
  }
}
watch(() => messages.value.length, syncMixGains, { immediate: true });

function canMix(m) {
  return !sending.value && !!m.finalVideo?.bgm_bed && !!m.finalVideo?.clean;
}

async function remixFinal(m) {
  if (mixBusy.value || !canMix(m)) return;
  mixBusy.value = true;
  try {
    const prevMixVersion = Number(m.finalVideo.mix_version) || 0;
    await mixRender(projectId.value, {
      video_gain_db: Number(mixVideoGain.value) || 0,
      bgm_gain_db: Number(mixBgmGain.value) || 0,
    });
    message.info("正在按新音量重新混音…");
    for (let i = 0; i < 120; i++) {
      await new Promise((resolve) => setTimeout(resolve, 2000));
      const project = await getProject(projectId.value);
      const fv = project.final_video || {};
      if ((Number(fv.mix_version) || 0) > prevMixVersion) {
        m.finalVideo = fv;
        message.success("混音已更新，可预览 / 下载配乐版");
        return;
      }
    }
    message.warning("混音耗时较长，请稍后刷新查看");
  } catch (e) {
    message.error(e.message || "混音失败（可能当前成片没有独立 BGM 声轨）");
  } finally {
    mixBusy.value = false;
  }
}

/* ────────────────────────── 提问回答 ────────────────────────── */
function submitAnswers(m) {
  const answers = {};
  for (const q of m.questions) {
    const v = (q._answer || "").trim();
    if (v) answers[q.field] = v;
  }
  if (!Object.keys(answers).length) return;
  for (const [k, v] of Object.entries(answers)) draft.value[k] = v;
  const summary = Object.entries(answers)
    .map(([k, v]) => `${FIELD_LABELS[k] || k}：${v}`)
    .join("；");
  m.questions = [];
  m.answered = true;
  send(summary);
}

const chooseOption = (q, opt) => {
  q._answer = opt;
};

/* ────────────────────────── 参数卡编辑 ────────────────────────── */
function startEdit(m) {
  const buf = {};
  for (const key of FIELD_ORDER) buf[key] = m.fields?.[key] ?? "";
  buf.duration_s = Number(m.fields?.duration_s) || DURATION_RANGE.default;
  m.editBuf = buf;
  m.editing = true;
}

function cancelEdit(m) {
  m.editing = false;
  m.editBuf = null;
}

function saveEdit(m) {
  const buf = m.editBuf || {};
  const missing = REQUIRED_FIELDS.filter((k) => !String(buf[k] ?? "").trim());
  if (missing.length) {
    message.warning(
      `这几项不能为空：${missing.map((k) => FIELD_LABELS[k]).join("、")}`,
    );
    return false;
  }
  const duration = Number(buf.duration_s);
  if (
    !Number.isFinite(duration) ||
    duration < DURATION_RANGE.min ||
    duration > DURATION_RANGE.max
  ) {
    message.warning(
      `时长需在 ${DURATION_RANGE.min}-${DURATION_RANGE.max} 秒之间`,
    );
    return false;
  }
  const next = { ...m.fields };
  for (const key of FIELD_ORDER) {
    next[key] =
      key === "duration_s"
        ? Math.round(duration)
        : String(buf[key] ?? "").trim();
  }
  m.fields = next;
  draft.value = { ...draft.value, ...next };
  m.dirty = true;
  m.editing = false;
  m.editBuf = null;
  message.success("创作参数已更新");
  return true;
}

async function confirmAndCreate(m) {
  if (m?.editing && !saveEdit(m)) return;
  const f = m?.fields ? { ...draft.value, ...m.fields } : draft.value;
  const missing = REQUIRED_FIELDS.filter((k) => !String(f[k] ?? "").trim());
  if (missing.length) {
    message.warning(
      `还缺必填字段：${missing.map((k) => FIELD_LABELS[k]).join("、")}`,
    );
    return;
  }
  creating.value = true;
  try {
    const data = await createProject({
      city: String(f.city).trim(),
      location: String(f.location).trim(),
      scene_type: String(f.scene_type),
      theme: String(f.theme).trim(),
      audience: f.audience || DEFAULT_AUDIENCE,
      style: f.style || DEFAULT_STYLE,
      duration_s: Number(f.duration_s) || DURATION_RANGE.default,
      aspect_ratio: f.aspect_ratio || "9:16",
      resolution: f.resolution || "1080p",
      video_model: f.video_model || "seedance-2.5",
      description: f.description || "",
      mode: f.mode || "story",
      language: f.language || DEFAULT_LANGUAGE,
    });
    message.success("项目已创建，开始检索实景参考图…");
    // 不跳转到表单页：在同一段对话里继续阶段②（骨架 → 搜图 → 选图）
    await startReferences(data.project_id);
  } catch (e) {
    if (e.status === 401) {
      clearSession();
      router.replace("/login");
      return;
    }
    message.error(e.message || "创建失败");
  } finally {
    creating.value = false;
  }
}

/* ────────────────────────── 输入框 ────────────────────────── */
const canSend = computed(
  () => !sending.value && inputText.value.trim().length > 0,
);

function onKeydown(e) {
  if (e.key === "Enter" && !e.shiftKey && !e.isComposing) {
    e.preventDefault();
    if (canSend.value) send();
  }
}

function autoGrow() {
  const el = document.querySelector(".composer-input textarea");
  if (!el) return;
  el.style.height = "24px";
  el.style.height = `${Math.min(el.scrollHeight, 200)}px`;
}

watch(inputText, autoGrow);

onMounted(() => {
  // 401 的善后交给页面处理（store 不依赖 router，避免循环引用）。
  setUnauthorizedHandler(() => {
    clearSession();
    resetSession({ force: true });
    message.error("登录已失效，请重新登录");
    router.replace("/login");
  });
  // 打开历史会话：watch(historyId, immediate) 已经把那条会话接回 store 了，
  // 卡片补拉也由 resumeSession 负责，这里只补一次贴底。
  if (props.historyId) {
    nextTick(() => settleScroll());
  } else {
    // 从工作台切回来时，直接落到最新一条消息，而不是停在会话开头。
    if (started.value) scrollToBottom(true);
    nextTick(() => {
      autoGrow();
      document.querySelector(".composer-input textarea")?.focus();
    });
    // 刷新/切页回来时接着阶段②（已有选图卡则不重复请求）
    resumeReferencesIfNeeded();
    // 阶段⑥（音色配乐）没有 SSE 连接：重拉选择卡，并接着轮询还在生成的自定义音色
    resumeMediaIfNeeded();
  }
});

onBeforeUnmount(() => {
  setUnauthorizedHandler(null);
  stopPreview();
  // 退出页面时如果灯箱还开着，把滚动锁还回去
  if (viewerImage.value) document.body.style.overflow = viewerPrevOverflow;
  for (const timer of settleScrollTimers) clearTimeout(timer);
  settleScrollTimers = [];
  if (tickTimer) {
    clearInterval(tickTimer);
    tickTimer = null;
  }
});
</script>

<template>
  <div class="agent-page">
    <!-- 上传自己的音色：一个隐藏的 file input 供所有音色卡复用 -->
    <input
      ref="voiceFileInput"
      type="file"
      class="media-file"
      accept="audio/*,.mp3,.wav,.m4a,.aac,.ogg,.oga,.opus,.flac,.webm,.mp4"
      tabindex="-1"
      aria-hidden="true"
      @change="onOwnVoicePicked"
    />
    <!-- 失败镜头更换参考图：同样复用唯一一个隐藏 file input -->
    <input
      ref="segmentRefInput"
      type="file"
      class="media-file"
      accept="image/*"
      tabindex="-1"
      aria-hidden="true"
      @change="onSegmentRefPicked"
    />
    <!-- 参考图卡「上传我的图」：和工作台一样按镜头上传自己的实景照片 -->
    <input
      ref="refUploadInput"
      type="file"
      class="media-file"
      accept="image/*"
      tabindex="-1"
      aria-hidden="true"
      @change="onRefUploadPicked"
    />
    <div class="stage" :class="{ hero: !started }">
      <!-- 打开历史会话时先读一下这条记录（读的是「接着聊」的现场，不是只读快照） -->
      <div v-if="resuming" class="history-state">
        <NSpin size="small" />
        <span>正在打开会话…</span>
      </div>
      <div v-else-if="resumeError" class="history-state">
        <span>{{ resumeError }}</span>
      </div>
      <!-- 首屏：居中引导（发出第一条消息后消失） -->
      <div v-if="!started" class="hero-head">
        <h1 class="hero-title">
          <img :src="logoUrl" class="hero-logo" alt="" aria-hidden="true" />
          <span class="hero-title-text"
            >绘好<span class="hero-em">浙江胜景</span></span
          >
        </h1>
        <p class="hero-sub">
          一句话描述需求，Agent 会自己查知识库、推断参数，拿不准的地方再问你
        </p>
      </div>

      <div v-if="started" ref="listRef" class="transcript" @scroll="onScroll">
        <div class="column">
          <div v-for="m in messages" :key="m.id" class="row" :class="m.role">
            <!-- 用户消息：右对齐气泡 -->
            <div v-if="m.role === 'user'" class="user-bubble">
              {{ m.content }}
            </div>

            <!-- 助手消息：满宽正文，无气泡 -->
            <div v-else class="assistant-body">
              <!-- 过程块（思考 / 工具），按发生顺序渲染 -->
              <template v-for="(b, bi) in m.blocks" :key="bi">
                <!-- 思考行 -->
                <div
                  v-if="b.kind === 'thinking'"
                  class="think-row"
                  :class="{ running: b.running, open: b.open }"
                >
                  <button
                    type="button"
                    class="think-head"
                    @click="toggleBlock(b)"
                  >
                    <PhLightbulb :size="14" class="think-icon" />
                    <span class="think-title">思考过程</span>
                    <span v-if="!b.open" class="think-dot" aria-hidden="true" />
                    <span
                      v-if="!b.open"
                      class="think-summary"
                      :class="{ live: b.running }"
                    >
                      {{ thinkingSummary(b) }}
                    </span>
                    <PhCaretDown :size="12" class="think-caret" />
                  </button>
                  <div v-if="b.open" class="think-detail">{{ b.text }}</div>
                </div>

                <!-- 阶段行（阶段②：检索/分析等长任务的进度） -->
                <div
                  v-else-if="b.kind === 'phase'"
                  class="phase-row"
                  :class="{ running: b.running }"
                >
                  <component
                    :is="b.running ? PhSpinnerGap : PhCheck"
                    :size="13"
                    class="phase-icon"
                    :class="{ spin: b.running }"
                  />
                  <span class="phase-text">{{ b.text }}</span>
                  <span v-if="phaseProgressText(b)" class="phase-progress">{{
                    phaseProgressText(b)
                  }}</span>
                </div>

                <!-- 工具行 -->
                <div
                  v-else-if="b.kind === 'tool'"
                  class="tool-row"
                  :class="{ fail: !b.ok }"
                >
                  <component
                    :is="b.running ? PhSpinnerGap : PhWrench"
                    :size="13"
                    class="tool-icon"
                    :class="{ spin: b.running }"
                  />
                  <span class="tool-name">{{
                    TOOL_LABELS[b.name] || b.name
                  }}</span>
                  <span v-if="b.summary" class="tool-dot" aria-hidden="true" />
                  <span v-if="b.summary" class="tool-summary">{{
                    b.summary
                  }}</span>
                  <span v-else-if="b.running" class="tool-summary live"
                    >执行中…</span
                  >
                </div>
              </template>

              <!-- 答复正文（流式）：按 Markdown 子集渲染，避免 **加粗** 原样露出来 -->
              <div v-if="m.answer" class="answer">
                <MarkdownText :text="m.answer" /><span
                  v-if="m.running"
                  class="caret"
                />
              </div>
              <!-- 等待首 token -->
              <div
                v-else-if="m.running && !m.blocks.length"
                class="running-line"
              >
                <span class="shimmer">正在思考…</span>
              </div>

              <!-- 提问 -->
              <div v-if="m.questions.length" class="question-box">
                <div v-for="(q, qi) in m.questions" :key="qi" class="q-item">
                  <div class="q-text">{{ q.question }}</div>
                  <div v-if="q.options && q.options.length" class="q-options">
                    <button
                      v-for="opt in q.options"
                      :key="opt"
                      type="button"
                      class="q-option"
                      :class="{ on: q._answer === opt }"
                      @click="chooseOption(q, opt)"
                    >
                      {{ opt }}
                    </button>
                  </div>
                  <NInput
                    v-else
                    v-model:value="q._answer"
                    size="small"
                    placeholder="输入回答…"
                  />
                </div>
                <NButton size="small" type="primary" @click="submitAnswers(m)">

                  <template #icon><PhCheck :size="13" /></template>
                  提交
                </NButton>
              </div>

              <!-- 创作参数卡 -->
              <div v-if="m.fields" class="params">
                <div class="params-head">
                  <PhSparkle :size="14" weight="fill" class="params-icon" />
                  <span class="params-title">已整理的创作参数</span>
                  <span v-if="m.dirty" class="dirty">已手动修改</span>
                  <button
                    v-if="!m.editing"
                    type="button"
                    class="edit-btn"
                    @click="startEdit(m)"
                  >
                    <PhPencilSimple :size="13" /> 修改
                  </button>
                </div>

                <div class="params-grid" :class="{ editing: m.editing }">
                  <div
                    v-for="k in FIELD_ORDER"
                    :key="k"
                    class="param"
                    :class="{
                      wide: k === 'description',
                      missing: !m.editing && isMissing(k, m.fields),
                    }"
                  >
                    <span class="param-key">
                      {{ FIELD_LABELS[k]
                      }}<i v-if="REQUIRED_FIELDS.includes(k)" class="req">*</i>
                    </span>
                    <template v-if="m.editing">
                      <NSelect
                        v-if="hasSelect(k)"
                        v-model:value="m.editBuf[k]"
                        :options="selectOptions(k, m.editBuf)"
                        :filterable="CREATABLE_FIELDS.has(k)"
                        :tag="CREATABLE_FIELDS.has(k)"
                        size="small"
                        placeholder="选择或输入"
                        @update:value="(v) => k === 'video_model' && onPickVideoModel(m, v)"
                      />
                      <NInputNumber
                        v-else-if="k === 'duration_s'"
                        v-model:value="m.editBuf[k]"
                        :min="DURATION_RANGE.min"
                        :max="DURATION_RANGE.max"
                        :step="5"
                        size="small"
                        style="width: 100%"
                      />
                      <NInput
                        v-else-if="k === 'description'"
                        v-model:value="m.editBuf[k]"
                        type="textarea"
                        :autosize="{ minRows: 2, maxRows: 5 }"
                        size="small"
                        placeholder="补充说明（可选）"
                      />
                      <NInput
                        v-else
                        v-model:value="m.editBuf[k]"
                        size="small"
                        placeholder="请输入"
                      />
                    </template>
                    <span v-else class="param-val">{{
                      displayValue(k, m.fields[k])
                    }}</span>
                  </div>
                </div>

                <div v-if="m.editing" class="edit-actions">
                  <span class="edit-hint">
                    带 <i class="req">*</i> 必填 · 时长
                    {{ DURATION_RANGE.min }}-{{ DURATION_RANGE.max }} 秒
                  </span>
                  <NButton size="small" @click="cancelEdit(m)">取消</NButton>
                  <NButton size="small" type="primary" @click="saveEdit(m)"
                    >保存</NButton
                  >
                </div>
                <NButton
                  v-else
                  class="create-btn"
                  block
                  type="primary"
                  :loading="creating"
                  @click="confirmAndCreate(m)"
                >
                  确认并创建项目
                </NButton>
              </div>

              <!-- 内容骨架卡（阶段②：大纲 / 镜头需求 / 风格，可直接改） -->
              <div v-if="m.plan" class="plan">
                <div class="plan-head">
                  <PhListChecks :size="14" class="plan-icon" />
                  <span class="plan-title">内容骨架</span>
                  <span v-if="m._stale" class="card-badge stale">已失效</span>
                  <span v-else-if="m._aiEdited" class="card-badge ai">AI 已修改</span>
                  <span class="plan-meta">
                    {{ m.plan.outline.length }} 段 · {{ m.plan.shots.length }} 个镜头 ·
                    共 {{ m.plan.duration_s }}s
                  </span>
                </div>

                <div class="plan-label">内容大纲</div>
                <div
                  v-for="(o, oi) in m.plan.outline"
                  :key="`o${oi}`"
                  class="plan-outline"
                >
                  <div class="plan-outline-head">
                    <span class="plan-index">{{ oi + 1 }}</span>
                    <NInput
                      v-model:value="o.title"
                      size="small"
                      placeholder="段落标题"
                      :disabled="m.plan.locked"
                    />
                    <!-- 秒数：数字、单位、加减分开排，输入框只负责数字，避免被后缀和按钮挤到裁字 -->
                    <div class="dur-stepper">
                      <button
                        type="button"
                        class="dur-btn"
                        :disabled="m.plan.locked"
                        aria-label="减少 1 秒"
                        title="减少 1 秒"
                        @click="bumpDuration(o, -1)"
                      >
                        <PhMinus :size="12" weight="bold" />
                      </button>
                      <NInputNumber
                        v-model:value="o.duration_s"
                        class="dur-field"
                        size="small"
                        :show-button="false"
                        :min="1"
                        :max="60"
                        :disabled="m.plan.locked"
                      />
                      <span class="dur-unit">秒</span>
                      <button
                        type="button"
                        class="dur-btn"
                        :disabled="m.plan.locked"
                        aria-label="增加 1 秒"
                        title="增加 1 秒"
                        @click="bumpDuration(o, 1)"
                      >
                        <PhPlus :size="12" weight="bold" />
                      </button>
                    </div>
                  </div>
                  <NInput
                    v-model:value="o.content"
                    type="textarea"
                    :autosize="{ minRows: 1, maxRows: 3 }"
                    size="small"
                    placeholder="这一段讲什么（不要写机位/景别）"
                    :disabled="m.plan.locked"
                  />
                </div>

                <div class="plan-label">镜头需求</div>
                <div
                  v-for="(s, si) in m.plan.shots"
                  :key="`s${si}`"
                  class="plan-shot"
                >
                  <span class="plan-index">{{ s.shot_index }}</span>
                  <NInput
                    v-model:value="s.subject"
                    size="small"
                    placeholder="画面主体"
                    :disabled="m.plan.locked"
                  />
                  <NSelect
                    v-model:value="s.shot_size"
                    :options="SHOT_SIZE_OPTIONS"
                    size="small"
                    style="width: 104px"
                    :disabled="m.plan.locked"
                  />
                  <NSelect
                    v-model:value="s.time_of_day"
                    :options="TIME_OF_DAY_OPTIONS"
                    size="small"
                    style="width: 96px"
                    :disabled="m.plan.locked"
                  />
                </div>

                <div class="plan-label">全片视觉风格</div>
                <div class="plan-style">
                  <div
                    v-for="item in STYLE_FIELDS"
                    :key="item.key"
                    class="style-item"
                    :data-key="item.key"
                  >
                    <span class="style-key">{{ item.label }}</span>
                    <!-- 锁定后只看不改：直接铺开显示全文 -->
                    <p v-if="m.plan.locked" class="style-readonly">
                      {{ m.plan.style[item.key] || "—" }}
                    </p>
                    <!-- 未锁定：默认收成一行，点一下才向下展开成可编辑的多行框 -->
                    <div
                      v-else-if="styleEditing !== item.key"
                      class="style-preview"
                      :class="{ empty: !m.plan.style[item.key] }"
                      role="button"
                      :aria-label="`编辑${item.label}`"
                      tabindex="0"
                      :title="m.plan.style[item.key]"
                      @click="beginStyleEdit(m, item.key)"
                      @keydown.enter.prevent="beginStyleEdit(m, item.key)"
                      @keydown.space.prevent="beginStyleEdit(m, item.key)"
                    >
                      {{ m.plan.style[item.key] || item.placeholder }}
                    </div>
                    <NInput
                      v-else
                      v-model:value="m.plan.style[item.key]"
                      type="textarea"
                      size="small"
                      :autosize="{ minRows: 1, maxRows: 8 }"
                      :placeholder="item.placeholder"
                      @blur="styleEditing = ''"
                    />
                  </div>
                </div>

                <NButton
                  class="plan-confirm"
                  block
                  type="primary"
                  :loading="busyWith('references')"
                  :disabled="!canConfirmPlan(m)"
                  @click="confirmPlan(m)"
                >
                  <template v-if="busyWith('references')">正在检索实景图…</template>
                  <template v-else-if="m.plan.locked">已确认</template>
                  <template v-else>
                    确认骨架并检索实景图（{{ m.plan.outline.length }} 段 /
                    {{ m.plan.shots.length }} 个镜头）
                  </template>
                </NButton>
              </div>

              <!-- 参考图卡（阶段②：按镜头选图） -->
              <div v-if="m.references" class="refs">
                <div class="refs-head">
                  <PhImage :size="14" class="refs-icon" />
                  <span class="refs-title">实景参考图</span>
                  <span v-if="m._stale" class="card-badge stale">已失效</span>
                  <span v-else-if="m._aiEdited" class="card-badge ai">AI 已修改</span>
                  <span class="refs-meta">
                    {{ m.references.shots.length }} 个镜头 · 已选
                    {{ selectedCount(m) }}/{{ m.references.shots.length }}
                  </span>
                  <!-- 补搜/换图：走重新检索接口，只更新选图卡、不推进阶段
                       （后端与对话里的 search_references 工具共用同一段逻辑） -->
                  <button
                    v-if="!m.references.locked && !m._stale"
                    type="button"
                    class="refs-retry"
                    :disabled="sending"
                    :title="
                      hasMissingCandidates(m)
                        ? '让 AI 补搜没有候选图的镜头'
                        : '让 AI 按镜头重新检索一批实景图'
                    "
                    @click="retryReferenceSearch(m)"
                  >
                    <PhArrowsClockwise :size="12" />
                    <span>{{
                      hasMissingCandidates(m) ? "补搜缺图镜头" : "重新找图"
                    }}</span>
                  </button>
                </div>
                <p v-if="hasLibraryCandidate(m)" class="refs-legend">
                  <span class="refs-legend-badge">素材库</span>
                  角标的图来自你的图片素材库（按镜头画面语义召回），其余为网上检索的实景图
                </p>
                <!-- 手动上传：工作台早就有，agent 选图卡这里补上同样的入口 -->
                <p
                  v-if="!m.references.locked && !m._stale"
                  class="refs-legend refs-upload-legend"
                >
                  <span class="refs-legend-badge upload">上传</span>
                  每个镜头末尾的虚线格可以补自己拍的实景照片，确认后会和检索到的图一起做视觉理解
                </p>

                <div
                  v-for="g in m.references.shots"
                  :key="g.shot_index"
                  class="ref-shot"
                >
                  <div class="ref-shot-head">
                    <span class="ref-shot-no">镜头 {{ g.shot_index }}</span>
                    <span class="ref-shot-desc">{{ g.line }}</span>
                  </div>
                  <div class="ref-thumbs">
                    <div
                      v-for="c in g.candidates"
                      :key="c.candidate_id"
                      class="ref-cell"
                    >
                      <button
                        type="button"
                        class="ref-thumb"
                        :class="{
                          on: m.selection?.[g.shot_index] === c.candidate_id,
                          locked: m.references.locked,
                          'from-library': c.provider === 'rag_library',
                          'from-user': c.provider === 'user',
                        }"
                        :aria-pressed="
                          m.selection?.[g.shot_index] === c.candidate_id
                        "
                        :title="refThumbHint(m, g, c)"
                        @click="onRefThumbClick(m, g, c)"
                      >
                        <img
                          :src="c.image_url"
                          :alt="c.title"
                          loading="lazy"
                          referrerpolicy="no-referrer"
                        />
                        <!-- 来源角标：素材库召回 / 自己上传，和网上搜到的图区分开 -->
                        <span
                          v-if="
                            c.provider === 'rag_library' ||
                            c.provider === 'user'
                          "
                          class="ref-badge"
                          :class="{ 'ref-badge-user': c.provider === 'user' }"
                          >{{
                            c.provider === "user" ? "我的图" : "素材库"
                          }}</span
                        >
                        <span
                          v-if="m.selection?.[g.shot_index] === c.candidate_id"
                          class="ref-check"
                        >
                          <PhCheck :size="11" weight="bold" />
                        </span>
                      </button>
                      <!-- 放大：和「选图」分开，未选中的图也能直接看大图 -->
                      <button
                        type="button"
                        class="ref-zoom"
                        title="查看大图"
                        aria-label="查看大图"
                        @click.stop="openViewer(g, c)"
                      >
                        <PhMagnifyingGlass :size="12" weight="bold" />
                      </button>
                    </div>
                    <span v-if="!g.candidates.length" class="ref-empty"
                      >这个镜头没有检索到图片，可以上传自己的图</span
                    >
                    <!-- 和工作台一致：千帆检索 / 素材库召回之外，每个镜头都能补自己的实景照片 -->
                    <button
                      v-if="!m.references.locked && !m._stale"
                      type="button"
                      class="ref-upload"
                      :disabled="sending || refUploadingShot !== null"
                      :title="`为镜头 ${g.shot_index} 上传自己的实景图（JPG / PNG / WEBP，≤12MB）`"
                      @click="triggerRefUpload(m, g)"
                    >
                      <PhSpinnerGap
                        v-if="refUploadingShot === g.shot_index"
                        :size="17"
                        class="ref-upload-spin"
                      />
                      <PhUploadSimple v-else :size="17" />
                      <span>{{
                        refUploadingShot === g.shot_index
                          ? "上传中…"
                          : "上传我的图"
                      }}</span>
                    </button>
                  </div>
                </div>

                <NButton
                  class="refs-confirm"
                  block
                  type="primary"
                  :loading="busyWith('copywriting')"
                  :disabled="!canConfirmRefs(m)"
                  @click="confirmReferenceSelection(m)"
                >
                  <template v-if="busyWith('copywriting')"
                    >正在理解画面并生成文案…</template
                  >
                  <template v-else-if="m.references.locked">已确认</template>
                  <template v-else>
                    确认参考图（{{ selectedCount(m) }} 张）
                  </template>
                </NButton>
              </div>

              <!-- 旁白文案卡（阶段④） -->
              <div v-if="m.copywriting" class="stage-card">
                <div class="stage-head">
                  <PhNotePencil :size="14" class="stage-icon" />
                  <span class="stage-title">旁白文案</span>
                  <span v-if="m._stale" class="card-badge stale">已失效</span>
                  <span v-else-if="m._aiEdited" class="card-badge ai">AI 已修改</span>
                  <span v-if="m.copywriting.locked" class="stage-done">已确认</span>
                </div>
                <NInput
                  v-model:value="m.copywriting.text"
                  type="textarea"
                  :autosize="{ minRows: 6, maxRows: 18 }"
                  :disabled="m.copywriting.locked"
                  placeholder="旁白文案（【0-15s】段落格式）"
                />
                <NButton
                  class="stage-confirm"
                  block
                  type="primary"
                  :loading="busyWith('storyboard')"
                  :disabled="!canConfirmCopywriting(m)"
                  @click="confirmCopywriting(m)"
                >
                  <template v-if="busyWith('storyboard')">正在生成分镜…</template>
                  <template v-else-if="m.copywriting.locked">已确认</template>
                  <template v-else>确认文案并生成分镜</template>
                </NButton>
                <NButton
                  v-if="m.copywriting.locked"
                  class="stage-secondary"
                  block
                  size="small"
                  text
                  :disabled="sending"
                  @click="reopenCopywriting(m)"
                >
                  返回修改文案
                </NButton>
              </div>

              <!-- 分镜卡（阶段⑤） -->
              <div v-if="m.storyboard" class="stage-card">
                <div class="stage-head">
                  <PhFilmSlate :size="14" class="stage-icon" />
                  <span class="stage-title">分镜表</span>
                  <span v-if="m._stale" class="card-badge stale">已失效</span>
                  <span v-else-if="m._aiEdited" class="card-badge ai">AI 已修改</span>
                  <span class="stage-meta">{{ m.storyboard.shots.length }} 个镜头</span>
                  <span v-if="m.storyboard.locked" class="stage-done">已确认</span>
                </div>
                <div
                  v-for="s in m.storyboard.shots"
                  :key="s.shot_id"
                  class="sb-shot"
                >
                  <div class="sb-shot-head">
                    <span class="sb-no">镜头 {{ s.shot_id }}</span>
                    <span class="sb-size">{{ s.shot_size }}</span>
                    <!-- 镜头时长：和内容大纲用同一条秒数步进器，4–15 秒 -->
                    <div class="dur-stepper">
                      <button
                        type="button"
                        class="dur-btn"
                        :disabled="m.storyboard.locked"
                        aria-label="减少 1 秒"
                        title="减少 1 秒"
                        @click="bumpDuration(s, -1, 4, 15)"
                      >
                        <PhMinus :size="12" weight="bold" />
                      </button>
                      <NInputNumber
                        v-model:value="s.duration_s"
                        class="dur-field"
                        size="small"
                        :show-button="false"
                        :min="4"
                        :max="15"
                        :disabled="m.storyboard.locked"
                      />
                      <span class="dur-unit">秒</span>
                      <button
                        type="button"
                        class="dur-btn"
                        :disabled="m.storyboard.locked"
                        aria-label="增加 1 秒"
                        title="增加 1 秒"
                        @click="bumpDuration(s, 1, 4, 15)"
                      >
                        <PhPlus :size="12" weight="bold" />
                      </button>
                    </div>
                  </div>
                  <!-- 两个文本框内容都很长，光靠 placeholder 区分不了：各挂一个常驻标签 -->
                  <div class="sb-field">
                    <span class="sb-field-label">旁白</span>
                    <NInput
                      v-model:value="s.narration"
                      type="textarea"
                      aria-label="旁白"
                      :autosize="{ minRows: 1, maxRows: 3 }"
                      size="small"
                      :disabled="m.storyboard.locked"
                      placeholder="这一镜要念出来的那句话"
                    />
                  </div>
                  <div class="sb-field">
                    <span class="sb-field-label">镜头提示词</span>
                    <NInput
                      v-model:value="s.prompt"
                      type="textarea"
                      aria-label="镜头提示词"
                      :autosize="{ minRows: 1, maxRows: 4 }"
                      size="small"
                      :disabled="m.storyboard.locked"
                      placeholder="主体、景别、光线、运镜…"
                    />
                  </div>
                </div>
                <NButton
                  class="stage-confirm"
                  block
                  type="primary"
                  :loading="busyWith('media')"
                  :disabled="!canConfirmStoryboard(m)"
                  @click="confirmStoryboard(m)"
                >
                  <template v-if="busyWith('media')">正在准备音色与配乐…</template>
                  <template v-else-if="m.storyboard.locked">已确认</template>
                  <template v-else>确认分镜，选择音色配乐</template>
                </NButton>
                <NButton
                  v-if="m.storyboard.locked"
                  class="stage-secondary"
                  block
                  size="small"
                  text
                  :disabled="sending"
                  @click="replanStoryboard(m)"
                >
                  重新规划分镜
                </NButton>
              </div>

              <!-- 音色配乐卡（阶段⑥） -->
              <div v-if="m.media" class="stage-card">
                <div class="stage-head">
                  <PhMicrophoneStage :size="14" class="stage-icon" />
                  <span class="stage-title">音色与配乐</span>
                  <span v-if="m._stale" class="card-badge stale">已失效</span>
                  <span v-else-if="m._aiEdited" class="card-badge ai">AI 已修改</span>
                  <span class="stage-meta">逐条可试听</span>
                </div>

                <div class="media-label">
                  参考音色
                  <span class="media-picked">已选：{{ selectedVoiceLabel(m) }}</span>
                </div>
                <div class="media-tabs">
                  <button
                    type="button"
                    class="media-tab"
                    :class="{ on: m.media._voice_tab !== 'mine' }"
                    @click="switchVoiceTab(m, 'preset')"
                  >
                    预设音色 <em>{{ m.media.voices.length }}</em>
                  </button>
                  <button
                    type="button"
                    class="media-tab"
                    :class="{ on: m.media._voice_tab === 'mine' }"
                    @click="switchVoiceTab(m, 'mine')"
                  >
                    我的音色 <em>{{ m.media.library_voices.length }}</em>
                  </button>
                </div>
                <p
                  v-if="m.media._voice_tab === 'mine' && !m.media.library_voices.length"
                  class="media-hint"
                >
                  还没有自己的音色。下方可以生成一条，或上传一段 3–10 秒清晰录音。
                </p>
                <div class="media-options">
                  <div
                    v-for="v in shownVoices(m)"
                    :key="v.voice_id"
                    class="media-opt"
                    :class="{
                      on: m.media._voice_id === v.voice_id,
                      muted: v.available === false,
                    }"
                    :title="v.description || ''"
                  >
                    <button
                      type="button"
                      class="media-opt-pick"
                      :disabled="v.available === false"
                      @click="pickVoice(m, v.voice_id)"
                    >
                      <span class="media-opt-name">{{ v.name }}</span>
                      <PhCheck
                        v-if="m.media._voice_id === v.voice_id"
                        :size="11"
                        weight="bold"
                        class="media-check"
                      />
                    </button>
                    <button
                      type="button"
                      class="media-play"
                      :class="{ playing: previewing === 'voice:' + v.voice_id }"
                      :aria-label="`试听 ${v.name}`"
                      :title="`试听 ${v.name}`"
                      @click="togglePreview('voice:' + v.voice_id, v.preview_url)"
                    >
                      <component
                        :is="previewing === 'voice:' + v.voice_id ? PhPause : PhPlay"
                        :size="10"
                        weight="fill"
                      />
                    </button>
                  </div>
                </div>
                <p v-if="selectedVoiceDescription(m)" class="media-hint">
                  {{ selectedVoiceDescription(m) }}
                </p>

                <div class="media-custom">
                  <div class="media-custom-head">
                    <b>定制音色</b>
                    <span>描述年龄感、音高、气质和语速，先生成一条试听样本再选用</span>
                  </div>
                  <NInput
                    v-model:value="m.media._custom_description"
                    type="textarea"
                    size="small"
                    :autosize="{ minRows: 2, maxRows: 4 }"
                    placeholder="例如：三十岁左右的女性，中低音，温柔克制，语速偏慢，像旅行作者讲故事"
                  />
                  <p v-if="customVoiceHint(m)" class="media-custom-warn">
                    {{ customVoiceHint(m) }}
                  </p>
                  <div class="media-custom-actions">
                    <NButton
                      size="small"
                      type="primary"
                      :loading="customVoiceBusy"
                      :disabled="sending || anyCandidateGenerating(m)"
                      @click="requestCustomVoice(m)"
                    >
                      {{
                        anyCandidateGenerating(m)
                          ? "正在生成试听样本…"
                          : "生成试听样本"
                      }}
                    </NButton>
                    <NButton
                      size="small"
                      :loading="voiceUploadBusy"
                      :disabled="sending"
                      @click="pickOwnVoice(m)"
                    >
                      <template #icon><PhUploadSimple :size="13" /></template>
                      上传我的音色
                    </NButton>
                  </div>
                  <div v-if="candidatesFor(m).length" class="media-candidates">
                    <div
                      v-for="c in candidatesFor(m)"
                      :key="c.task_id"
                      class="media-candidate"
                      :class="c.status"
                      :title="c.description || ''"
                    >
                      <div class="media-candidate-info">
                        <b>{{ candidateTitle(c) }}</b>
                        <small
                          v-if="c.description && c.status === 'completed'"
                          class="desc"
                          >{{ c.description }}</small
                        >
                        <small v-if="c.status === 'completed'" class="ok">
                          试听满意后点「使用此音色」
                        </small>
                        <small v-else-if="c.status === 'generating'" class="live">
                          {{ c.message || "正在生成试听样本…" }}
                          <template v-if="c.progress"> · {{ c.progress }}%</template>
                        </small>
                        <small
                          v-else
                          class="fail"
                          :title="c.result?.error_detail || c.error || ''"
                          >{{ candidateErrorText(c) }}</small
                        >
                      </div>
                      <button
                        v-if="c.result?.preview_url"
                        type="button"
                        class="media-play"
                        :class="{ playing: previewing === 'candidate:' + c.task_id }"
                        aria-label="试听自定义音色"
                        title="试听自定义音色"
                        @click="
                          togglePreview(
                            'candidate:' + c.task_id,
                            c.result.preview_url,
                          )
                        "
                      >
                        <component
                          :is="
                            previewing === 'candidate:' + c.task_id
                              ? PhPause
                              : PhPlay
                          "
                          :size="10"
                          weight="fill"
                        />
                      </button>
                      <NButton
                        v-if="c.status === 'completed'"
                        size="tiny"
                        :type="
                          m.media._voice_task_id === c.task_id
                            ? 'primary'
                            : 'default'
                        "
                        :disabled="sending"
                        @click="pickCandidate(m, c)"
                      >
                        {{
                          m.media._voice_task_id === c.task_id
                            ? "已选用"
                            : "使用此音色"
                        }}
                      </NButton>
                      <PhSpinnerGap
                        v-else-if="c.status === 'generating'"
                        :size="14"
                        class="media-candidate-spin spin"
                      />
                      <NButton
                        v-else-if="c.status === 'failed'"
                        size="tiny"
                        :disabled="sending || anyCandidateGenerating(m)"
                        @click="requestCustomVoice(m)"
                      >
                        重新生成
                      </NButton>
                    </div>
                  </div>
                  <div v-if="m.media._candidate_poll_error" class="media-poll-warn">
                    <span>{{ m.media._candidate_poll_error }}</span>
                    <button
                      type="button"
                      class="media-retry"
                      @click="retryCandidatePolling(m)"
                    >
                      重新查询
                    </button>
                  </div>
                </div>

                <div class="media-label">
                  <PhMusicNotes :size="12" class="media-label-icon" /> 背景音乐
                  <span class="media-picked">已选：{{ bgmLabel(m) }}</span>
                </div>
                <div class="media-options">
                  <div class="media-opt" :class="{ on: m.media._explicit_none }">
                    <button
                      type="button"
                      class="media-opt-pick"
                      @click="selectNoBgm(m)"
                    >
                      <span class="media-opt-name">无 BGM</span>
                      <PhCheck
                        v-if="m.media._explicit_none"
                        :size="11"
                        weight="bold"
                        class="media-check"
                      />
                    </button>
                  </div>
                  <div
                    v-for="b in m.media.bgm"
                    :key="b.bgm_id"
                    class="media-opt"
                    :class="{
                      on: !m.media._explicit_none && m.media._bgm_id === b.bgm_id,
                    }"
                    :title="
                      [b.description, b.scene, b.duration]
                        .filter(Boolean)
                        .join(' · ')
                    "
                  >
                    <button
                      type="button"
                      class="media-opt-pick"
                      @click="pickBgm(m, b.bgm_id)"
                    >
                      <span class="media-opt-name">{{ b.title || b.bgm_id }}</span>
                      <PhCheck
                        v-if="
                          !m.media._explicit_none &&
                          m.media._bgm_id === b.bgm_id
                        "
                        :size="11"
                        weight="bold"
                        class="media-check"
                      />
                    </button>
                    <button
                      type="button"
                      class="media-play"
                      :class="{ playing: previewing === 'bgm:' + b.bgm_id }"
                      :aria-label="`试听 ${b.title}`"
                      :title="`试听 ${b.title}`"
                      @click="togglePreview('bgm:' + b.bgm_id, b.preview_url)"
                    >
                      <component
                        :is="previewing === 'bgm:' + b.bgm_id ? PhPause : PhPlay"
                        :size="10"
                        weight="fill"
                      />
                    </button>
                  </div>
                </div>

                <!-- AI 选曲建议：对齐工作台「AI 选曲方向」 -->
                <div class="bgm-recommend">
                  <NButton
                    size="small"
                    :loading="m.media._music_recommendation_status === 'recommending'"
                    :disabled="sending"
                    @click="requestBgmRecommendation(m)"
                  >
                    {{
                      m.media._music_recommendation_status === "recommending"
                        ? "正在分析选曲方向…"
                        : "AI 选曲建议"
                    }}
                  </NButton>
                  <div
                    v-if="m.media._music_recommendation"
                    class="bgm-recommend-body"
                  >
                    <p class="bgm-recommend-line">
                      <b>风格：</b>{{ m.media._music_recommendation.style }}
                    </p>
                    <p class="bgm-recommend-line">
                      <b>节奏：</b>{{ m.media._music_recommendation.tempo }}
                    </p>
                    <p class="bgm-recommend-line">
                      <b>乐器：</b>{{ m.media._music_recommendation.instruments }}
                    </p>
                    <p class="bgm-recommend-line">
                      <b>情绪：</b>{{ m.media._music_recommendation.mood }}
                    </p>
                    <p class="bgm-recommend-line">
                      <b>理由：</b>{{ m.media._music_recommendation.reason }}
                    </p>
                    <p
                      v-if="m.media._music_recommendation.search_keywords?.length"
                      class="bgm-recommend-line"
                    >
                      <b>检索词：</b>{{
                        m.media._music_recommendation.search_keywords.join("、")
                      }}
                    </p>
                  </div>
                  <p
                    v-if="m.media._music_recommendation_warning"
                    class="bgm-recommend-warning"
                  >
                    {{ m.media._music_recommendation_warning }}
                  </p>
                </div>

                <NButton
                  class="stage-confirm"
                  block
                  type="primary"
                  :loading="busyWith('generate')"
                  :disabled="!canConfirmMedia(m)"
                  @click="confirmMediaAndGenerate(m)"
                >
                  <template v-if="busyWith('generate')"
                    >正在逐镜头生成视频…</template
                  >
                  <template v-else>{{
                    m.segmentResults ? "重新生成全部镜头" : "确认并逐镜头生成视频"
                  }}</template>
                </NButton>
              </div>

              <!-- 镜头生成结果：4/4 只是跑完，失败的镜头要能看见原因并单独重试 -->
              <div v-if="m.segmentResults?.length" class="stage-card">
                <div class="stage-head">
                  <PhFilmStrip :size="14" class="stage-icon" />
                  <span class="stage-title">镜头生成结果</span>
                  <span class="stage-meta">
                    {{ segmentCount(m, "completed") }} 成功<template
                      v-if="segmentCount(m, 'failed')"
                    >
                      · {{ segmentCount(m, "failed") }} 失败</template
                    >
                  </span>
                </div>
                <div
                  v-for="item in m.segmentResults"
                  :key="item.segment_id"
                  class="shot-result"
                  :class="item.status"
                >
                  <div class="shot-result-head">
                    <span class="shot-result-no"
                      >镜头 {{ item.shot_ids?.join(" / ") || item.segment_id }}</span
                    >
                    <span class="shot-result-state">{{
                      segmentStatusLabel(item.status)
                    }}</span>
                  </div>
                  <video
                    v-if="item.status === 'completed' && item.video_url"
                    class="shot-result-video"
                    :src="item.video_url"
                    controls
                    preload="metadata"
                    playsinline
                  />
                  <div
                    v-if="item.status === 'completed' && item.video_url"
                    class="shot-result-links"
                  >
                    <span class="shot-result-duration">{{
                      ((item.duration_ms || 0) / 1000).toFixed(1)
                    }} 秒</span>
                    <a
                      :href="item.video_url"
                      target="_blank"
                      rel="noopener"
                      class="shot-result-link"
                      >单独打开成片 →</a
                    >
                  </div>
                  <p
                    v-if="item.status === 'failed'"
                    class="shot-result-error"
                    :title="item.error"
                  >
                    {{ segmentErrorText(item) }}
                  </p>

                  <!-- 旁白 / 画面提示词常驻展示，点「编辑镜头」换成输入框：
                       生成出来之后也能改，改完「保存并重新生成」即生效 -->
                  <div v-if="!item._editing" class="shot-result-copy">
                    <p class="shot-result-prompt">
                      <b>旁白：</b>{{ item.narration || "—" }}
                    </p>
                    <p class="shot-result-prompt" :title="item.prompt">
                      <b>画面：</b>{{ item.prompt || "—" }}
                    </p>
                  </div>
                  <div v-else class="shot-result-edit">
                    <div class="sb-field">
                      <span class="sb-field-label">旁白</span>
                      <NInput
                        v-model:value="item._editNarration"
                        type="textarea"
                        :autosize="{ minRows: 1, maxRows: 3 }"
                        size="small"
                        placeholder="这一镜要念出来的那句话"
                      />
                    </div>
                    <div class="sb-field">
                      <span class="sb-field-label">镜头提示词</span>
                      <NInput
                        v-model:value="item._editPrompt"
                        type="textarea"
                        :autosize="{ minRows: 1, maxRows: 4 }"
                        size="small"
                        placeholder="主体、景别、光线、运镜…"
                      />
                    </div>
                    <div class="sb-field">
                      <span class="sb-field-label">
                        时长（秒）
                        <em class="sb-field-hint">改时长会重排全片时间线</em>
                      </span>
                      <NInputNumber
                        v-model:value="item._editDuration"
                        size="small"
                        :min="4"
                        :max="15"
                        :step="1"
                        :show-button="true"
                      />
                    </div>
                  </div>

                  <!-- 当前参考图：换图后先把选中的图展示在这里，用户确认后再点「重新生成」 -->
                  <div v-if="item.reference_images?.length" class="shot-result-refs">
                    <span class="shot-result-refs-label">参考图</span>
                    <img
                      v-for="ref in item.reference_images"
                      :key="ref.asset_id"
                      class="shot-result-ref"
                      :src="ref.url"
                      :alt="ref.name"
                      :title="ref.name"
                      loading="lazy"
                      referrerpolicy="no-referrer"
                    />
                  </div>

                  <!-- 操作区：已生成 / 失败 / 待重生成的镜头都能改、重生成、换参考图
                       （换参考图分「本机上传」和「素材库选图」两个独立入口） -->
                  <div
                    v-if="!['generating', 'pending'].includes(item.status)"
                    class="shot-result-actions"
                  >
                    <template v-if="!item._editing">
                      <NButton
                        size="tiny"
                        :disabled="!!segmentBusy || sending"
                        @click="startSegmentEdit(item)"
                        >编辑镜头</NButton
                      >
                      <NButton
                        size="tiny"
                        :loading="segmentBusy === item.segment_id"
                        :disabled="!!segmentBusy || sending"
                        @click="retrySegment(m, item)"
                        >重新生成</NButton
                      >
                    </template>
                    <template v-else>
                      <NButton
                        size="tiny"
                        type="primary"
                        :loading="segmentBusy === item.segment_id"
                        :disabled="!!segmentBusy || sending"
                        @click="saveSegmentEdit(m, item)"
                        >保存并重新生成</NButton
                      >
                      <NButton
                        size="tiny"
                        :disabled="!!segmentBusy || sending"
                        @click="cancelSegmentEdit(item)"
                        >取消</NButton
                      >
                    </template>
                    <!-- 更换参考图拆成两个入口：本机上传 / 平台素材库选图 -->
                    <NButton
                      size="tiny"
                      :disabled="!!segmentBusy || sending"
                      title="从电脑里选择一张图片上传"
                      @click="pickSegmentReference(m, item)"
                      >上传参考图</NButton
                    >
                    <NButton
                      size="tiny"
                      :disabled="!!segmentBusy || sending"
                      title="从平台已保存的图片素材库里选一张"
                      @click="openSegmentRefLibrary(m, item)"
                      >素材库选图</NButton
                    >
                  </div>
                </div>
                <p v-if="segmentProgress" class="shot-result-progress">
                  {{ segmentProgress }}
                </p>
              </div>

              <!-- 生成完成后：合成成片按钮 -->
              <div v-if="m.renderReady && !m.finalVideo" class="stage-card">
                <NButton
                  class="stage-confirm"
                  block
                  type="primary"
                  :disabled="sending"
                  :loading="busyWith('render')"
                  @click="startRender()"
                >
                  {{ busyWith('render') ? "正在合成成片…" : "合成最终成片" }}
                </NButton>
              </div>

              <!-- 成片卡（阶段⑦） -->
              <div v-if="m.finalVideo" class="stage-card">
                <div class="stage-head">
                  <PhFilmStrip :size="14" class="stage-icon" />
                  <span class="stage-title">成片已生成</span>
                  <span class="stage-meta">{{ m.finalVideo.default_variant }}</span>
                </div>
                <video
                  v-if="m.finalVideo.preview_url || m.finalVideo.url"
                  class="final-video"
                  :src="m.finalVideo.preview_url || m.finalVideo.url"
                  controls
                  preload="metadata"
                />
                <div class="final-links">
                  <a
                    v-if="m.finalVideo.url"
                    :href="m.finalVideo.url"
                    target="_blank"
                    download
                    class="final-download"
                  >
                    下载成片
                  </a>
                  <a
                    v-if="m.finalVideo.clean?.url"
                    :href="m.finalVideo.clean.url"
                    target="_blank"
                    download
                    class="final-download"
                  >
                    下载原声版
                  </a>
                  <a
                    v-if="m.finalVideo.with_bgm?.url"
                    :href="m.finalVideo.with_bgm.url"
                    target="_blank"
                    download
                    class="final-download"
                  >
                    下载配乐版
                  </a>
                </div>

                <!-- 混音：成片后还能分别调原声轨/配乐轨音量再合成（工作台 mixRender） -->
                <div v-if="canMix(m)" class="mix-panel">
                  <div class="mix-head">混音音量（试听后调节，单位 dB）</div>
                  <div class="mix-row">
                    <span class="mix-label">原声轨</span>
                    <NInputNumber
                      v-model:value="mixVideoGain"
                      size="small"
                      :min="-60"
                      :max="0"
                      :step="1"
                      :show-button="true"
                      :disabled="mixBusy"
                    />
                  </div>
                  <div class="mix-row">
                    <span class="mix-label">配乐轨</span>
                    <NInputNumber
                      v-model:value="mixBgmGain"
                      size="small"
                      :min="-60"
                      :max="0"
                      :step="1"
                      :show-button="true"
                      :disabled="mixBusy"
                    />
                  </div>
                  <NButton
                    size="small"
                    type="primary"
                    :loading="mixBusy"
                    :disabled="sending"
                    @click="remixFinal(m)"
                  >
                    {{ mixBusy ? "正在混音…" : "重新混音" }}
                  </NButton>
                </div>
              </div>
            </div>
          </div>
        </div>
      </div>

      <!-- 历史回看：不显示输入框，就是一段已经聊完的对话 -->
      <footer class="composer" :class="{ inline: !started }">
        <div class="composer-card">
          <NInput
            v-model:value="inputText"
            class="composer-input"
            type="textarea"
            :autosize="{ minRows: 1, maxRows: 8 }"
            :placeholder="
              step >= 8
                ? '成片已生成，可让我改、问我，或说「重新合成」'
                : step === 7
                  ? '说「继续」合成成片，或让我改、问我'
                  : step === 6
                    ? '说「继续生成」，或让我换音色/配乐'
                    : step === 5
                      ? '说「确认分镜」，或让我改某个镜头'
                      : step === 4
                        ? '说「确认文案」，或让我改写文案'
                        : step === 3
                          ? '说「确认参考图」，或让我重新找图/换图'
                          : step === 2
                            ? '说「确认骨架」，或让我改骨架'
                            : started
                              ? '描述需求或给我指令，Enter 发送'
                              : '描述你想做的宣传片…'
            "
            :disabled="sending"
            @keydown="onKeydown"
          />
          <div class="composer-foot">
            <div class="composer-tools">
              <div class="agent-model-badge" title="编排 Agent 模型（后端 agent provider 固定）">
                <PhSparkle :size="12" weight="fill" class="agent-model-icon" />
                <span>{{ AGENT_MODEL_LABEL }}</span>
              </div>
            </div>
            <NButton
              class="send-btn"
              type="primary"
              circle
              :disabled="!canSend"
              :loading="sending"
              @click="send()"
            >
              <template #icon><PhPaperPlaneTilt :size="15" /></template>
            </NButton>
          </div>
        </div>

        <!-- 首屏：示例需求，点一下填进输入框 -->
        <div v-if="!started" class="hero-suggests">
          <button
            v-for="s in SUGGESTS"
            :key="s"
            type="button"
            class="suggest"
            @click="useSuggest(s)"
          >
            {{ s }}
          </button>
        </div>
      </footer>
    </div>

    <!-- 参考图点击放大：全屏观片灯箱（放大镜 / 已选图再点 / Esc 或点空白处关闭） -->
    <Teleport to="body">
      <Transition name="photo-viewer">
        <div
          v-if="viewerImage"
          class="photo-viewer"
          role="dialog"
          aria-modal="true"
          :aria-label="`${viewerImage.title}，大图预览`"
          @click.self="closeViewer"
          @keydown.tab.prevent
        >
          <button
            ref="viewerCloseRef"
            type="button"
            class="photo-viewer-close"
            aria-label="关闭大图"
            title="关闭（Esc）"
            @click="closeViewer"
          >
            <PhX :size="18" weight="bold" />
          </button>
          <figure class="photo-viewer-frame">
            <img
              v-if="!viewerFailed"
              class="photo-viewer-img"
              :src="viewerImage.url"
              :alt="viewerImage.title"
              referrerpolicy="no-referrer"
              @error="viewerFailed = true"
            />
            <div v-else class="photo-viewer-fail">这张图暂时无法预览</div>
            <figcaption class="photo-viewer-caption">
              <span v-if="viewerImage.shotNo" class="pv-shot"
                >镜头 {{ viewerImage.shotNo }}</span
              >
              <span class="pv-title">{{ viewerImage.title }}</span>
              <span v-if="viewerImage.line" class="pv-line">{{
                viewerImage.line
              }}</span>
              <span class="pv-hint">点击图片外的空白处或按 Esc 关闭</span>
            </figcaption>
          </figure>
        </div>
      </Transition>
    </Teleport>

    <!-- 更换镜头参考图 · 从平台图片素材库选图 -->
    <ReferenceLibraryPicker
      v-model:show="refLibraryOpen"
      title="从素材库选参考图"
      :busy-id="refLibraryApplying"
      @select="applySegmentRefFromLibrary"
    />
  </div>
</template>

<style scoped>
/* ── 变量：对齐 DSH 的排版阶梯（正文 14/24、次要 13/20、说明 12/18） ── */
.agent-page {
  --col-width: min(calc(100% - 48px), 1120px);
  --fs-body: 14px;
  --lh-body: 24px;
  --fs-secondary: 13px;
  --lh-secondary: 20px;
  --ink-primary: var(--color-ink);
  --ink-secondary: var(--color-ink-sub);
  --ink-tertiary: var(--color-ink-muted, var(--color-ink-sub));

  display: flex;
  flex-direction: column;
  /* 铺满 AppShell 给的整屏高度（页脚已隐藏）：消息区自己滚，输入框固定在底部 */
  height: 100%;
  min-height: 0;
  background: var(--color-bg);
  color: var(--ink-primary);
  font-family: var(--font-sans);
}

/* ── 会话区 ── */
.stage {
  flex: 1 1 auto;
  min-height: 0;
  display: flex;
  flex-direction: column;
}
/* 首屏：内容整体居中（DSH 首页形态） */
.stage.hero {
  justify-content: center;
  padding: 0 24px 6vh;
}
.hero-head {
  width: min(100%, calc(1120px + 32px));
  margin: 0 auto 26px;
  text-align: center;
}
.hero-title {
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 14px;
  margin: 0 0 12px;
  font-family: var(--font-serif);
  font-size: 40px;
  font-weight: 800;
  letter-spacing: 2px;
  line-height: 1.2;
  color: var(--ink-primary);
}
.hero-logo {
  width: 62px;
  height: 62px;
  flex: none;
  object-fit: contain;
  filter: drop-shadow(0 8px 18px var(--shadow-primary));
}
.hero-em {
  color: var(--color-primary);
}
.hero-sub {
  margin: 0;
  font-size: 14px;
  line-height: 1.7;
  color: var(--ink-secondary);
}
/* 历史回看：加载 / 出错占位（不占用顶部空间，居中一行） */.history-state {
  display: flex;
  align-items: center;
  gap: 8px;
  margin: 0 auto;
  color: var(--ink-tertiary);
  font-size: var(--fs-secondary);
  line-height: var(--lh-secondary);
}

.transcript {
  flex: 1 1 auto;
  min-height: 0;
  overflow-y: auto;
  overflow-x: clip;
  padding: 20px 0 8px;
  scrollbar-gutter: stable;
}
.column {
  width: var(--col-width);
  margin: 0 auto;
  display: flex;
  flex-direction: column;
  gap: 18px;
  padding-bottom: 8px;
}
.row {
  display: flex;
  min-width: 0;
}
.row.user {
  justify-content: flex-end;
}

/* 用户气泡：右对齐、软底、无边框 */
.user-bubble {
  max-width: min(calc(var(--col-width) * 0.66), 82%);
  padding: 9px 14px;
  border-radius: 16px;
  background: var(--color-primary-fade);
  color: var(--ink-primary);
  font-size: var(--fs-body);
  line-height: var(--lh-body);
  white-space: pre-wrap;
  word-break: break-word;
}

/* 助手正文：满宽、无气泡、无头像（DSH 形态） */
.assistant-body {
  min-width: 0;
  flex: 1 1 auto;
  display: flex;
  flex-direction: column;
  gap: 6px;
  font-size: var(--fs-body);
  line-height: var(--lh-body);
}
.answer {
  word-break: break-word;
  color: var(--ink-primary);
}
.caret {
  display: inline-block;
  width: 2px;
  height: 1em;
  margin-left: 2px;
  vertical-align: -2px;
  background: var(--color-primary);
  animation: caret-blink 1s step-end infinite;
}
@keyframes caret-blink {
  50% {
    opacity: 0;
  }
}

/* ── 思考行（DSH ReasoningRow 形态：24px 一行，可展开） ── */
.think-row {
  min-width: 0;
}
.think-head {
  display: flex;
  align-items: center;
  gap: 6px;
  width: 100%;
  height: 24px;
  padding: 0;
  border: 0;
  background: none;
  color: var(--ink-tertiary);
  font-family: var(--font-sans);
  font-size: var(--fs-secondary);
  line-height: var(--lh-secondary);
  text-align: left;
  cursor: pointer;
}
.think-head:hover {
  color: var(--ink-secondary);
}
.think-icon {
  flex: none;
  color: var(--color-gold-text, var(--color-gold));
}
.think-title {
  flex: none;
}
.think-dot {
  flex: none;
  width: 2px;
  height: 2px;
  margin: 0 8px;
  border-radius: 1px;
  background: var(--ink-tertiary);
  opacity: 0.7;
}
.think-summary {
  flex: 1 1 auto;
  min-width: 0;
  overflow: hidden;
  white-space: nowrap;
  text-overflow: ellipsis;
}
/* 流式中：右侧渐隐 + 流光 */
.think-summary.live {
  mask-image: linear-gradient(to right, black calc(100% - 48px), transparent);
  background: linear-gradient(
    90deg,
    var(--ink-tertiary) 0%,
    var(--color-primary) 40%,
    var(--ink-tertiary) 80%
  );
  background-size: 220% 100%;
  -webkit-background-clip: text;
  background-clip: text;
  color: transparent;
  animation: shimmer-move 1.8s linear infinite;
}
@keyframes shimmer-move {
  0% {
    background-position: 120% 0;
  }
  100% {
    background-position: -60% 0;
  }
}
.think-caret {
  flex: none;
  color: var(--ink-tertiary);
  transition: transform 0.15s;
}
.think-row.open .think-caret {
  transform: rotate(180deg);
}
.think-detail {
  max-height: 320px;
  overflow-y: auto;
  padding: 2px 4px 4px 20px;
  color: var(--ink-secondary);
  font-size: var(--fs-secondary);
  line-height: var(--lh-secondary);
  white-space: pre-wrap;
  word-break: break-word;
  /* 长链条思考内部滚动，不把下面的答复与参数卡顶出视口 */
  scrollbar-width: thin;
}

/* ── 工具行 ── */
.tool-row {
  display: flex;
  align-items: center;
  gap: 6px;
  height: 22px;
  color: var(--ink-tertiary);
  font-size: var(--fs-secondary);
  line-height: var(--lh-secondary);
}
.tool-row.fail {
  color: #c0392b;
}
.tool-icon {
  flex: none;
}
.tool-icon.spin {
  animation: spin 1s linear infinite;
}
@keyframes spin {
  to {
    transform: rotate(360deg);
  }
}
.tool-name {
  flex: none;
}
.tool-dot {
  flex: none;
  width: 2px;
  height: 2px;
  margin: 0 6px;
  border-radius: 1px;
  background: currentColor;
  opacity: 0.7;
}
.tool-summary {
  flex: 1 1 auto;
  min-width: 0;
  overflow: hidden;
  white-space: nowrap;
  text-overflow: ellipsis;
}
.tool-summary.live {
  animation: pulse 1.4s ease-in-out infinite;
}
@keyframes pulse {
  50% {
    opacity: 0.45;
  }
}
.running-line {
  color: var(--ink-tertiary);
  font-size: var(--fs-secondary);
}
.shimmer {
  background: linear-gradient(
    90deg,
    var(--ink-tertiary) 0%,
    var(--color-primary) 40%,
    var(--ink-tertiary) 80%
  );
  background-size: 220% 100%;
  -webkit-background-clip: text;
  background-clip: text;
  color: transparent;
  animation: shimmer-move 1.8s linear infinite;
}

/* ── 阶段行（阶段②：检索 / 分析等长任务） ── */
.phase-row {
  display: flex;
  align-items: center;
  gap: 6px;
  height: 22px;
  color: var(--ink-tertiary);
  font-size: var(--fs-secondary);
  line-height: var(--lh-secondary);
}
.phase-icon { flex: none; }
.phase-icon.spin { animation: spin 1s linear infinite; }
.phase-text { flex: none; }
.phase-progress {
  flex: 1 1 auto;
  min-width: 0;
  overflow: hidden;
  white-space: nowrap;
  text-overflow: ellipsis;
  opacity: 0.75;
}

/* ── 内容骨架卡（阶段②） ── */
.plan {
  display: flex;
  flex-direction: column;
  gap: 10px;
  margin-top: 6px;
  padding: 14px 16px;
  border: 1px solid var(--color-border);
  border-radius: 12px;
  background: var(--color-card);
}
.plan-head { display: flex; align-items: center; gap: 7px; }
.plan-icon { color: var(--color-primary); flex: none; }
.plan-title { font-size: var(--fs-body); font-weight: 600; }
.plan-meta { margin-left: auto; font-size: 11.5px; color: var(--ink-tertiary); }
.plan-label {
  margin-top: 2px;
  font-size: 12px;
  font-weight: 650;
  color: var(--ink-secondary);
  letter-spacing: 0.3px;
}
.plan-outline { display: flex; flex-direction: column; gap: 6px; }
.plan-outline-head { display: flex; align-items: center; gap: 8px; }
/* 标题输入吃掉剩余宽度；右侧秒数是固定宽的一条，不参与收缩 */
.plan-outline-head > :deep(.n-input) { flex: 1 1 auto; min-width: 0; }
/* 秒数步进器：− / 数字 / 秒 / + 一条胶囊，输入框只负责数字，不会被后缀和按钮挤到裁字 */
.dur-stepper {
  flex: none;
  display: flex;
  align-items: center;
  gap: 3px;
  height: 30px;
  padding: 0 5px;
  box-sizing: border-box;
  border: 1px solid var(--color-border);
  border-radius: 8px;
  background: var(--color-card);
  transition: border-color 0.15s, box-shadow 0.15s;
}
.dur-stepper:hover { border-color: var(--color-primary-light); }
.dur-stepper:focus-within {
  border-color: var(--color-primary);
  box-shadow: 0 0 0 2px var(--color-primary-fade);
}
.dur-stepper .dur-btn {
  flex: none;
  display: grid;
  place-items: center;
  width: 20px;
  height: 22px;
  padding: 0;
  border: 0;
  border-radius: 6px;
  background: transparent;
  color: var(--ink-secondary);
  cursor: pointer;
  line-height: 0;
}
.dur-stepper .dur-btn:hover:not(:disabled) { background: var(--color-primary-fade); color: var(--color-primary); }
.dur-stepper .dur-btn:focus-visible { outline: 2px solid var(--color-primary); outline-offset: -2px; }
.dur-stepper .dur-btn:disabled { opacity: 0.4; cursor: default; }
.dur-stepper .dur-unit { flex: none; font-size: 12px; color: var(--ink-tertiary); }
.dur-stepper :deep(.dur-field) { flex: none; width: 46px; }
/* 数字区只保留纯文本：Naive 输入框自带的边框/背景都去掉，外面由胶囊统一描边 */
.dur-stepper :deep(.dur-field .n-input) { background-color: transparent; box-shadow: none; }
.dur-stepper :deep(.dur-field .n-input__border),
.dur-stepper :deep(.dur-field .n-input__state-border) { display: none; }
.dur-stepper :deep(.dur-field .n-input__input-el) { text-align: center; font-variant-numeric: tabular-nums; }
.dur-stepper :deep(.dur-field .n-input-wrapper) { padding: 0; }
.plan-index {
  flex: none;
  width: 20px;
  text-align: center;
  font-size: 12px;
  font-weight: 650;
  color: var(--color-primary-deep);
}
.plan-shot {
  display: grid;
  grid-template-columns: 20px minmax(0, 1fr) 104px 96px;
  gap: 8px;
  align-items: center;
}
.plan-style { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 10px 8px; }
/* 风格字段：默认收成一行（超出省略号），点开才展开成多行编辑；窄栏自动单列铺满 */
.style-item { display: flex; flex-direction: column; gap: 4px; min-width: 0; }
.style-key { font-size: 11.5px; font-weight: 600; letter-spacing: 0.3px; color: var(--ink-tertiary); }
.style-preview {
  display: block;
  box-sizing: border-box;
  height: 30px;
  padding: 0 10px;
  border: 1px solid var(--color-border);
  border-radius: 8px;
  background: var(--color-card);
  color: var(--color-ink-sub);
  font-size: 13px;
  line-height: 28px;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
  cursor: text;
  transition: border-color 0.15s, background-color 0.15s;
}
.style-preview:hover { border-color: var(--color-primary-light); background: var(--color-primary-fade); }
.style-preview.empty { color: var(--ink-tertiary); }
.style-preview:focus-visible { outline: 2px solid var(--color-primary); outline-offset: 1px; }
.style-readonly { margin: 0; font-size: 13px; line-height: 1.6; color: var(--color-ink-sub); white-space: pre-wrap; overflow-wrap: anywhere; }
.plan-confirm { letter-spacing: 1px; }

/* ── 参考图卡（按镜头选图） ── */
.refs {
  display: flex;
  flex-direction: column;
  gap: 14px;
  margin-top: 6px;
  padding: 14px 16px;
  border: 1px solid var(--color-border);
  border-radius: 12px;
  background: var(--color-card);
}
.refs-head { display: flex; align-items: center; gap: 7px; }
.refs-icon { color: var(--color-primary); flex: none; }
.refs-title { font-size: var(--fs-body); font-weight: 600; }
.refs-meta { margin-left: auto; font-size: 11.5px; color: var(--ink-tertiary); }
/* 补搜/换图：安静的次级按钮，别和底部「确认参考图」抢主按钮 */
.refs-retry {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  flex: none;
  padding: 2px 8px;
  border: 1px solid var(--color-border);
  border-radius: 999px;
  background: transparent;
  color: var(--ink-secondary);
  font-size: 11.5px;
  line-height: 20px;
  cursor: pointer;
  transition: border-color 0.15s, color 0.15s, background 0.15s;
}
.refs-retry:hover:not(:disabled) {
  border-color: var(--color-primary);
  color: var(--color-primary-deep);
  background: var(--color-primary-soft, rgba(46, 125, 112, 0.06));
}
.refs-retry:disabled { opacity: 0.55; cursor: not-allowed; }
/* 来源说明：素材库 RAG 召回是「你自己的图」，和网上检索的图混排时要说清楚 */
.refs-legend {
  display: flex;
  align-items: center;
  gap: 6px;
  margin: -4px 0 0;
  font-size: 11.5px;
  line-height: 1.6;
  color: var(--ink-tertiary);
}
.refs-legend-badge {
  flex: none;
  padding: 0 6px;
  border-radius: 999px;
  background: var(--color-primary);
  color: #fff;
  font-size: 10px;
  line-height: 16px;
  letter-spacing: 0.5px;
}
/* 手动上传说明的角标：虚线框，和实心「素材库」角标区分开 */
.refs-legend-badge.upload {
  border: 1px dashed var(--border-dashed);
  background: transparent;
  color: var(--ink-tertiary);
}
.ref-shot { display: flex; flex-direction: column; gap: 7px; }
.ref-shot-head { display: flex; align-items: baseline; gap: 8px; font-size: var(--fs-secondary); }
.ref-shot-no { flex: none; font-weight: 650; color: var(--color-primary-deep); }
.ref-shot-desc { color: var(--ink-secondary); overflow-wrap: anywhere; }
.ref-thumbs { display: flex; flex-wrap: wrap; gap: 8px; }
/* 缩略图 + 右下角放大镜：放大按钮和「选图」按钮是兄弟节点，
   躲开 <button> 里不能再套 <button> 的坑，也方便单独定位。 */
.ref-cell {
  position: relative;
  display: inline-flex;
  flex: none;
}
.ref-thumb {
  position: relative;
  width: 132px;
  height: 88px;
  padding: 0;
  border: 2px solid transparent;
  border-radius: 8px;
  overflow: hidden;
  background: var(--color-bg);
  cursor: pointer;
  transition: border-color 0.15s, transform 0.15s;
}
.ref-thumb img {
  display: block;
  width: 100%;
  height: 100%;
  object-fit: cover;
  transition: transform 0.25s ease;
}
.ref-thumb:hover { border-color: var(--color-primary-light, var(--color-primary)); }
.ref-thumb:hover img { transform: scale(1.045); }
.ref-thumb.on { border-color: var(--color-primary); }
/* 参考图确认后不再选图：点缩略图 = 看大图 */
.ref-thumb.locked { cursor: zoom-in; }
.ref-zoom {
  position: absolute;
  right: 5px;
  bottom: 5px;
  z-index: 2;
  display: grid;
  place-items: center;
  width: 22px;
  height: 22px;
  padding: 0;
  border: 1px solid var(--scrim-border);
  border-radius: 50%;
  background: var(--scrim);
  color: var(--on-photo);
  cursor: zoom-in;
  opacity: 0.88;
  transition: background 0.15s, opacity 0.15s, transform 0.15s;
}
.ref-cell:hover .ref-zoom,
.ref-zoom:focus-visible { opacity: 1; }
.ref-zoom:hover { background: var(--scrim-hover); transform: scale(1.08); }
.ref-zoom:focus-visible { outline: 2px solid var(--color-primary); outline-offset: 1px; }
.ref-check {
  position: absolute;
  top: 4px;
  right: 4px;
  display: grid;
  place-items: center;
  width: 17px;
  height: 17px;
  border-radius: 50%;
  background: var(--color-primary);
  color: #fff;
}
/* 素材库 RAG 召回：左上角角标 + 内描边，和网上搜来的图一眼分开 */
.ref-badge {
  position: absolute;
  top: 4px;
  left: 4px;
  z-index: 2;
  padding: 0 6px;
  border-radius: 999px;
  background: var(--color-primary);
  color: #fff;
  font-size: 10px;
  font-weight: 600;
  line-height: 16px;
  letter-spacing: 1px;
  box-shadow: 0 1px 4px rgb(0 0 0 / 22%);
  pointer-events: none;
}
.ref-thumb.from-library { box-shadow: inset 0 0 0 1px var(--color-primary-fade); }
.ref-thumb.from-user { box-shadow: inset 0 0 0 1px var(--color-gold-light); }
/* 用户自己上传的图：金色角标，和素材库（主色）一眼分开 */
.ref-badge.ref-badge-user {
  background: linear-gradient(110deg, var(--color-gold), var(--color-gold-ink));
}
/* 「上传我的图」：和缩略图同尺寸的虚线格子，对齐工作台 ReferenceSelectView 的上传卡片 */
.ref-upload {
  display: flex;
  flex: none;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 5px;
  width: 132px;
  height: 88px;
  padding: 0;
  border: 1.5px dashed var(--border-dashed);
  border-radius: 8px;
  background: var(--surface-sunken);
  color: var(--ink-tertiary);
  font-size: 11.5px;
  cursor: pointer;
  transition: border-color 0.15s, color 0.15s, background 0.15s;
}
.ref-upload:hover:not(:disabled) {
  border-color: var(--color-primary);
  color: var(--color-primary);
  background: var(--color-primary-fade);
}
.ref-upload:focus-visible { outline: 2px solid var(--color-primary); outline-offset: 1px; }
.ref-upload:disabled { cursor: progress; opacity: 0.75; }
.ref-upload-spin { animation: spin 1s linear infinite; }
.ref-empty { align-self: center; font-size: 12px; color: var(--ink-tertiary); }
.refs-confirm { letter-spacing: 1px; }

/* ── 参考图大图：全屏观片灯箱（点击缩略图放大） ── */
.photo-viewer {
  position: fixed;
  inset: 0;
  z-index: 4000;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 14px;
  padding: clamp(18px, 4vw, 56px);
  box-sizing: border-box;
  background:
    radial-gradient(120% 80% at 50% 38%, var(--lightbox-sheen), transparent 62%),
    var(--lightbox-bg);
  color: var(--on-photo);
  font-family: var(--font-sans);
  cursor: zoom-out;
}
.photo-viewer-close {
  position: absolute;
  top: clamp(12px, 2.4vw, 26px);
  right: clamp(12px, 2.4vw, 26px);
  display: grid;
  place-items: center;
  width: 38px;
  height: 38px;
  padding: 0;
  border: 1px solid var(--lightbox-hairline);
  border-radius: 50%;
  background: var(--lightbox-sheen);
  color: var(--on-photo);
  cursor: pointer;
  transition: background 0.15s, transform 0.15s;
}
.photo-viewer-close:hover { background: var(--scrim-hover); transform: scale(1.06); }
.photo-viewer-close:focus-visible { outline: 2px solid var(--on-photo); outline-offset: 2px; }
.photo-viewer-frame {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 14px;
  max-width: 100%;
  margin: 0;
  cursor: default;
  animation: photo-viewer-pop 0.24s cubic-bezier(0.22, 0.7, 0.3, 1) both;
}
.photo-viewer-img {
  display: block;
  width: auto;
  height: auto;
  max-width: min(92vw, 1440px);
  max-height: 72vh;
  border: 1px solid var(--lightbox-hairline);
  border-radius: 10px;
  box-shadow: 0 26px 70px rgba(0, 0, 0, 0.55);
  object-fit: contain;
}
.photo-viewer-fail {
  display: grid;
  place-items: center;
  min-width: min(60vw, 460px);
  min-height: 220px;
  padding: 24px;
  border: 1px dashed var(--lightbox-hairline);
  border-radius: 10px;
  color: var(--on-photo-soft);
  font-size: 13px;
}
.photo-viewer-caption {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 3px;
  max-width: min(92vw, 900px);
  text-align: center;
}
.pv-shot {
  font-size: 11.5px;
  letter-spacing: 0.14em;
  color: var(--on-photo-soft);
  text-transform: uppercase;
}
.pv-title { font-size: 14.5px; font-weight: 600; color: var(--on-photo); }
.pv-line { font-size: 12.5px; line-height: 1.6; color: var(--on-photo-soft); }
.pv-hint { margin-top: 4px; font-size: 11.5px; color: var(--on-photo-soft); opacity: 0.7; }

.photo-viewer-enter-active,
.photo-viewer-leave-active { transition: opacity 0.2s ease; }
.photo-viewer-enter-from,
.photo-viewer-leave-to { opacity: 0; }

@keyframes photo-viewer-pop {
  from { opacity: 0; transform: translateY(8px) scale(0.94); }
  to { opacity: 1; transform: none; }
}

@media (hover: none) {
  .ref-zoom { opacity: 1; }
}
@media (max-width: 640px) {
  .photo-viewer-img { max-height: 64vh; }
  .photo-viewer-close { width: 34px; height: 34px; }
}

/* ── 各阶段卡片（文案 / 分镜 / 音色配乐 / 成片） ── */
.stage-card {
  display: flex;
  flex-direction: column;
  gap: 10px;
  margin-top: 6px;
  padding: 14px 16px;
  border: 1px solid var(--color-border);
  border-radius: 12px;
  background: var(--color-card);
}
.stage-head { display: flex; align-items: center; gap: 7px; }
.stage-icon { color: var(--color-primary); flex: none; }
.stage-title { font-size: var(--fs-body); font-weight: 600; }
.stage-meta { font-size: 11.5px; color: var(--ink-tertiary); }
.stage-done {
  margin-left: auto;
  font-size: 11px;
  padding: 0 7px;
  border-radius: 999px;
  border: 1px solid var(--color-gold);
  color: var(--color-gold-text, var(--color-gold));
  line-height: 17px;
}
.stage-confirm { letter-spacing: 1px; }
.stage-secondary { margin-top: -2px; color: var(--ink-tertiary); }

/* 分镜镜头行 */
.sb-shot { display: flex; flex-direction: column; gap: 6px; }
.sb-shot-head { display: flex; align-items: center; gap: 8px; }
.sb-no { flex: none; font-weight: 650; color: var(--color-primary-deep); font-size: var(--fs-secondary); }
.sb-size { flex: none; font-size: 11.5px; color: var(--ink-tertiary); }
.sb-shot-head .dur-stepper { margin-left: auto; }
/* 分镜字段标签：placeholder 一填内容就看不见了，旁白/提示词必须常驻可辨 */
.sb-field { display: flex; flex-direction: column; gap: 3px; }
.sb-field-label {
  display: flex;
  align-items: baseline;
  gap: 6px;
  font-size: 11.5px;
  font-weight: 650;
  color: var(--ink-secondary);
}
.sb-field-hint {
  font-style: normal;
  font-weight: 500;
  font-size: 11px;
  color: var(--ink-tertiary);
}

/* 音色配乐选择 */
.media-label {
  margin-top: 2px;
  font-size: 12px;
  font-weight: 650;
  color: var(--ink-secondary);
  display: flex;
  align-items: center;
  gap: 4px;
}
.media-label-icon { color: var(--ink-tertiary); }
.media-picked {
  margin-left: auto;
  max-width: 55%;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-weight: 500;
  font-size: 11.5px;
  color: var(--color-primary);
}
.media-tabs { display: flex; align-items: center; gap: 2px; }
.media-tab {
  padding: 3px 9px;
  border: 1px solid transparent;
  border-radius: 999px;
  background: transparent;
  color: var(--ink-secondary);
  font-family: var(--font-sans);
  font-size: 12px;
  cursor: pointer;
  transition: all 0.15s;
}
.media-tab em {
  font-style: normal;
  margin-left: 2px;
  color: var(--ink-tertiary);
}
.media-tab:hover { color: var(--color-primary); }
.media-tab.on {
  background: var(--color-primary-fade);
  color: var(--color-primary);
  font-weight: 650;
}
.media-tab.on em { color: var(--color-primary); }
.media-hint { margin: 0; font-size: 11.5px; color: var(--ink-tertiary); }
.media-options { display: flex; flex-wrap: wrap; gap: 6px; }
/* AI 选曲建议 */
.bgm-recommend { display: flex; flex-direction: column; gap: 6px; }
.bgm-recommend-body {
  display: flex;
  flex-direction: column;
  gap: 3px;
  padding: 8px 10px;
  border: 1px dashed var(--color-border);
  border-radius: 8px;
  background: var(--color-bg);
}
.bgm-recommend-line {
  margin: 0;
  font-size: 11.5px;
  line-height: 1.55;
  color: var(--ink-secondary);
}
.bgm-recommend-line b { font-weight: 650; color: var(--ink-primary); }
.bgm-recommend-warning {
  margin: 0;
  font-size: 11.5px;
  color: var(--color-gold-text, var(--color-gold));
}
.media-opt {
  display: inline-flex;
  align-items: center;
  gap: 1px;
  padding: 1px 2px 1px 1px;
  border: 1px solid var(--color-border);
  border-radius: 999px;
  background: var(--color-bg);
  color: var(--ink-primary);
  font-family: var(--font-sans);
  font-size: 12.5px;
  transition: all 0.15s;
}
.media-opt:hover { border-color: var(--color-primary); }
.media-opt.on {
  border-color: var(--color-primary);
  background: var(--color-primary);
  color: var(--color-on-primary);
  font-weight: 600;
}
.media-opt.muted { opacity: 0.5; }
.media-opt-pick {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 4px 4px 4px 9px;
  border: 0;
  border-radius: 999px;
  background: transparent;
  color: inherit;
  font: inherit;
  cursor: pointer;
}
.media-opt-pick:disabled { cursor: not-allowed; }
.media-opt-name { white-space: nowrap; }
.media-check { flex: none; }
.media-play {
  flex: none;
  display: grid;
  place-items: center;
  width: 19px;
  height: 19px;
  margin-right: 1px;
  border: 0;
  border-radius: 50%;
  background: transparent;
  color: inherit;
  cursor: pointer;
  opacity: 0.55;
  transition: opacity 0.15s, background 0.15s;
}
.media-play:hover { opacity: 1; background: var(--color-primary-fade); }
.media-opt.on .media-play:hover { background: rgba(255, 255, 255, 0.16); }
.media-play.playing { opacity: 1; }
.media-opt-pick:focus-visible,
.media-play:focus-visible,
.media-tab:focus-visible {
  outline: 2px solid var(--color-primary);
  outline-offset: 1px;
}

/* 自定义音色：生成试听 / 上传 / 候选列表 */
.media-file { display: none; }
.media-custom {
  display: flex;
  flex-direction: column;
  gap: 8px;
  margin-top: 2px;
  padding: 10px 12px;
  border: 1px dashed var(--color-border);
  border-radius: 10px;
  background: var(--color-bg);
}
.media-custom-head {
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  gap: 6px;
}
.media-custom-head b { font-size: 12.5px; }
.media-custom-head span { font-size: 11.5px; color: var(--ink-tertiary); }
.media-custom-warn {
  margin: 0;
  font-size: 11.5px;
  line-height: 1.55;
  color: var(--color-gold-text);
}
.media-custom-actions { display: flex; flex-wrap: wrap; gap: 8px; }
.media-candidates { display: flex; flex-direction: column; gap: 6px; }
.media-candidate {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 7px 9px;
  border: 1px solid var(--color-border);
  border-radius: 8px;
  background: var(--color-card);
}
.media-candidate.completed { border-color: var(--color-primary-light, var(--color-primary)); }
/* 失败说明通常较长：让它独占一行，重试按钮落到下一行右侧 */
.media-candidate.failed { flex-wrap: wrap; }
.media-candidate.failed .media-candidate-info { flex: 1 1 100%; }
.media-candidate.failed .n-button { margin-left: auto; }
.media-candidate-info {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 2px;
}
.media-candidate-info b {
  font-size: 12.5px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.media-candidate-info small {
  font-size: 11.5px;
  color: var(--ink-tertiary);
  display: -webkit-box;
  -webkit-box-orient: vertical;
  -webkit-line-clamp: 2;
  overflow: hidden;
}
.media-candidate-info small.desc { color: var(--ink-secondary); }
.media-candidate-info small.ok { color: var(--color-primary); }
.media-candidate-info small.live { color: var(--color-gold-text, var(--color-gold)); }
.media-candidate-info small.fail { color: var(--color-danger, #c0392b); }
.media-candidate-spin { color: var(--color-primary); }
.media-candidate-spin.spin { animation: spin 1s linear infinite; }
.media-poll-warn {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
  padding: 7px 9px;
  border: 1px solid var(--color-gold);
  border-radius: 8px;
  background: var(--color-gold-fade);
  color: var(--color-gold-text);
  font-size: 11.5px;
  line-height: 1.5;
}
.media-poll-warn span { flex: 1 1 220px; min-width: 0; }
.media-retry {
  flex: none;
  padding: 0;
  border: 0;
  background: transparent;
  color: inherit;
  font: inherit;
  font-weight: 650;
  text-decoration: underline;
  cursor: pointer;
}

/* 窄屏：候选的描述占满一行，播放/选用按钮落到第二行，避免文字被挤成省略号 */
@media (max-width: 640px) {
  .media-candidate { flex-wrap: wrap; }
  .media-candidate-info { flex: 1 1 100%; }
  .media-candidate .media-play { margin-left: auto; }
}

/* 镜头生成结果 */
.shot-result {
  display: flex;
  flex-direction: column;
  gap: 6px;
  padding: 9px 10px;
  border: 1px solid var(--color-border);
  border-radius: 8px;
  background: var(--color-bg);
}
.shot-result.failed {
  border-color: var(--color-gold);
  background: var(--color-gold-fade);
}
.shot-result-head { display: flex; align-items: center; gap: 8px; }
.shot-result-no {
  font-size: 12.5px;
  font-weight: 650;
  color: var(--color-primary-deep);
}
.shot-result.failed .shot-result-no { color: var(--color-gold-text); }
.shot-result-state { font-size: 11.5px; color: var(--ink-tertiary); }
.shot-result.failed .shot-result-state { color: var(--color-gold-text); }
.shot-result-error {
  margin: 0;
  font-size: 11.5px;
  line-height: 1.55;
  color: var(--color-gold-text);
}
.shot-result-video {
  width: 100%;
  max-height: 220px;
  border-radius: 6px;
  background: #000;
}
.shot-result-links {
  display: flex;
  align-items: center;
  gap: 10px;
  font-size: 11.5px;
  color: var(--ink-tertiary);
}
.shot-result-duration { flex: none; }
.shot-result-prompt {
  margin: 0;
  font-size: 11.5px;
  line-height: 1.55;
  color: var(--ink-secondary);
  display: -webkit-box;
  -webkit-box-orient: vertical;
  -webkit-line-clamp: 2;
  overflow: hidden;
}
.shot-result-prompt b { font-weight: 650; }
.shot-result-copy { display: flex; flex-direction: column; gap: 2px; }
.shot-result-edit { display: flex; flex-direction: column; gap: 6px; }
/* 当前参考图：换图后先在这里展示，确认后再手动重新生成 */
.shot-result-refs {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
}
.shot-result-refs-label {
  flex: none;
  font-size: 11px;
  color: var(--ink-tertiary);
}
.shot-result-ref {
  width: 64px;
  height: 44px;
  object-fit: cover;
  border-radius: 5px;
  border: 1px solid var(--color-border);
  background: var(--color-bg);
}
.shot-result-actions {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
}
.shot-result-link {
  font-size: 11.5px;
  color: var(--color-primary);
  text-decoration: none;
}
.shot-result-link:hover { text-decoration: underline; }
.shot-result-progress { margin: 0; font-size: 11.5px; color: var(--ink-secondary); }

/* 成片 */
.final-video {
  width: 100%;
  max-height: 360px;
  border-radius: 8px;
  background: #000;
}
.final-links { display: flex; flex-wrap: wrap; gap: 8px; }
.final-download {
  padding: 5px 12px;
  border: 1px solid var(--color-border);
  border-radius: 8px;
  color: var(--color-primary);
  font-size: 12.5px;
  text-decoration: none;
  transition: all 0.15s;
}
.final-download:hover { background: var(--color-primary-fade); border-color: var(--color-primary); }
/* 混音面板 */
.mix-panel {
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding: 10px 12px;
  border: 1px solid var(--color-border);
  border-radius: 8px;
  background: var(--color-bg);
}
.mix-head { font-size: 12px; font-weight: 650; color: var(--ink-secondary); }
.mix-row { display: flex; align-items: center; gap: 10px; }
.mix-label { flex: none; width: 52px; font-size: 12px; color: var(--ink-secondary); }

/* ── 提问 ── */
.question-box {
  display: flex;
  flex-direction: column;
  gap: 10px;
  padding: 12px 14px;
  border: 1px solid var(--color-border);
  border-radius: 12px;
  background: var(--color-card);
}
.q-item {
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.q-text {
  font-size: var(--fs-secondary);
  color: var(--ink-primary);
}
.q-options {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}
.q-option {
  padding: 4px 11px;
  border: 1px solid var(--color-border);
  border-radius: 999px;
  background: var(--color-bg);
  color: var(--ink-primary);
  font-family: var(--font-sans);
  font-size: 12.5px;
  cursor: pointer;
  transition: all 0.15s;
}
.q-option:hover {
  border-color: var(--color-primary);
}
.q-option.on {
  border-color: var(--color-primary);
  background: var(--color-primary);
  color: var(--color-on-primary);
}

/* ── 参数卡 ── */
.params {
  margin-top: 6px;
  padding: 14px 16px;
  border: 1px solid var(--color-border);
  border-radius: 12px;
  background: var(--color-card);
}
.params-head {
  display: flex;
  align-items: center;
  gap: 7px;
  margin-bottom: 12px;
}
.params-icon {
  color: var(--color-gold);
  flex: none;
}
.params-title {
  font-size: var(--fs-body);
  font-weight: 600;
  color: var(--ink-primary);
}
.dirty {
  padding: 0 7px;
  border-radius: 999px;
  border: 1px solid var(--color-gold);
  color: var(--color-gold-text, var(--color-gold));
  font-size: 11px;
  line-height: 17px;
}
.edit-btn {
  margin-left: auto;
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 3px 10px;
  border: 1px solid var(--color-border);
  border-radius: 999px;
  background: transparent;
  color: var(--ink-secondary);
  font-family: var(--font-sans);
  font-size: 12px;
  cursor: pointer;
  transition: all 0.15s;
}
.edit-btn:hover {
  border-color: var(--color-primary);
  color: var(--color-primary);
  background: var(--color-primary-fade);
}
.params-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 0 32px;
  margin-bottom: 14px;
}
.params-grid.editing {
  gap: 10px 32px;
}
.param {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 12px;
  padding: 7px 0;
  border-bottom: 1px solid var(--divider-primary);
  font-size: var(--fs-secondary);
  line-height: var(--lh-secondary);
  min-width: 0;
}
.param.wide {
  grid-column: 1 / -1;
}
/* 长文本（补充说明）按段落读，不用右对齐 */
.param.wide:not(.editing) {
  flex-direction: column;
  align-items: stretch;
  gap: 3px;
}
.params-grid:not(.editing) .param.wide .param-val {
  text-align: left;
  font-weight: 400;
}
.params-grid.editing .param {
  flex-direction: column;
  align-items: stretch;
  gap: 4px;
  padding: 2px 0 8px;
}
.param-key {
  flex: none;
  color: var(--ink-secondary);
}
.req {
  font-style: normal;
  color: var(--color-gold-text, var(--color-gold));
  margin-left: 1px;
}
.param-val {
  color: var(--ink-primary);
  font-weight: 500;
  text-align: right;
  overflow-wrap: anywhere;
}
.param.missing .param-key,
.param.missing .param-val {
  color: #c0392b;
}
.edit-actions {
  display: flex;
  align-items: center;
  gap: 8px;
}
.edit-hint {
  margin-right: auto;
  font-size: 11.5px;
  color: var(--ink-tertiary);
}
.create-btn {
  letter-spacing: 1px;
}

/* ── 输入区（DSH composer card） ── */
.composer {
  flex: none;
  padding: 8px 24px 16px;
  background: linear-gradient(to top, var(--color-bg) 70%, transparent);
}
/* 首屏里输入框不再贴底，而是跟随居中内容 */
.composer.inline {
  padding: 0;
  background: none;
}
.composer.inline .composer-card {
  width: min(100%, calc(1120px + 32px));
}
.hero-suggests {
  width: min(100%, calc(1120px + 32px));
  margin: 14px auto 0;
  display: flex;
  flex-wrap: wrap;
  justify-content: center;
  gap: 8px;
}
.suggest {
  padding: 6px 14px;
  border: 1px solid var(--color-border);
  border-radius: 999px;
  background: var(--color-card);
  color: var(--ink-secondary);
  font-family: var(--font-sans);
  font-size: 12.5px;
  line-height: 1.6;
  cursor: pointer;
  transition: all 0.15s;
}
.suggest:hover {
  border-color: var(--color-primary);
  color: var(--color-primary);
  background: var(--color-primary-fade);
}
.composer-card {
  width: min(calc(100% - 0px), calc(1120px + 32px));
  margin: 0 auto;
  padding: 8px 8px 6px;
  border: 1px solid var(--color-border);
  border-radius: 16px;
  background: var(--color-card);
  box-shadow: 0 2px 10px rgba(0, 0, 0, 0.05);
  transition:
    border-color 0.15s,
    box-shadow 0.15s;
}
.composer-card:focus-within {
  border-color: var(--color-primary-light, var(--color-primary));
  box-shadow: 0 2px 14px rgba(15, 118, 110, 0.12);
}
.composer-input :deep(.n-input__textarea-el) {
  line-height: var(--lh-body);
  font-size: var(--fs-body);
}
.composer-input :deep(.n-input__border),
.composer-input :deep(.n-input__state-border) {
  display: none;
}
.composer-foot {
  display: flex;
  align-items: center;
  justify-content: flex-end;
  gap: 10px;
  padding: 2px 2px 0 6px;
}
.composer-tools {
  display: flex;
  align-items: center;
  gap: 4px;
  min-width: 0;
}
/* 新会话入口已从发送条移除：侧边栏「+」保留同一能力（AppShell） */
/* 模型选择：发送条左下角展示编排 Agent 模型（固定）；视频模型在阶段①参数卡里选 */
.agent-model-badge {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 4px 9px;
  border: none;
  border-radius: 8px;
  background: transparent;
  color: var(--ink-secondary);
  font-family: var(--font-sans);
  font-size: 13px;
  line-height: 1.5;
}
.agent-model-icon {
  color: var(--color-primary);
}
/* 旧视频模型下拉样式保留（不再使用，避免样式断档） */
.model-picker-wrap {
  position: relative;
  flex: none;
}
.model-picker {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 4px 8px;
  border: none;
  border-radius: 8px;
  background: transparent;
  color: var(--ink-secondary);
  font-family: var(--font-sans);
  font-size: 13px;
  line-height: 1.5;
  cursor: pointer;
  transition:
    background 0.15s,
    color 0.15s;
}
.model-picker:hover,
.model-picker[aria-expanded="true"] {
  background: var(--color-primary-fade);
  color: var(--color-primary);
}
.model-caret {
  flex: none;
  transition: transform 0.15s;
}
.model-caret.open {
  transform: rotate(180deg);
}
.model-menu {
  position: absolute;
  right: 0;
  bottom: calc(100% + 8px);
  z-index: 20;
  min-width: 168px;
  padding: 5px;
  border: 1px solid var(--color-border);
  border-radius: 12px;
  background: var(--color-card);
  box-shadow: var(--shadow-card);
}
.model-option {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 18px;
  width: 100%;
  padding: 7px 9px;
  border: none;
  border-radius: 8px;
  background: transparent;
  color: var(--ink-primary);
  font-family: var(--font-sans);
  font-size: 13px;
  text-align: left;
  cursor: pointer;
  transition: background 0.12s, color 0.12s;
}
.model-option:hover {
  background: var(--color-primary-fade);
}
.model-option.on {
  color: var(--color-primary);
  font-weight: 600;
}
.model-check {
  flex: none;
}
.send-btn {
  flex: none;
}

.card-badge {
  flex: none;
  font-size: 11px;
  line-height: 1;
  padding: 3px 7px;
  border-radius: 999px;
  font-weight: 600;
}
.card-badge.stale {
  color: #b45309;
  background: #fef3c7;
}
.card-badge.ai {
  color: #7c3aed;
  background: #ede9fe;
}

@media (max-width: 900px) {
  .agent-page {
    --col-width: calc(100% - 32px);
  }
  .composer {
    padding: 8px 16px 12px;
  }
  .params-grid {
    grid-template-columns: minmax(0, 1fr);
  }
  .plan-style {
    grid-template-columns: minmax(0, 1fr);
  }
  .think-detail {
    padding-left: 14px;
  }
  .hero-title {
    gap: 10px;
    font-size: 28px;
    letter-spacing: 1.5px;
  }
  .hero-logo {
    width: 44px;
    height: 44px;
  }
}
</style>
