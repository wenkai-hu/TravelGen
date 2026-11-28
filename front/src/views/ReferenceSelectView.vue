<script setup>
import {
  computed,
  nextTick,
  onBeforeUnmount,
  onMounted,
  ref,
  watch,
} from "vue";
import { useRoute, useRouter } from "vue-router";
import { NAlert, NButton, NInput, NModal, useMessage } from "naive-ui";
import {
  PhArrowLeft,
  PhArrowRight,
  PhCheck,
  PhGear,
  PhLink,
  PhMagnifyingGlass,
  PhMapPin,
  PhPlus,
  PhUploadSimple,
  PhX,
} from "@phosphor-icons/vue";
import {
  addReferenceSource,
  confirmProjectReferences,
  createQuickStoryboard,
  getProjectReferences,
  retryProject,
} from "../api";
import { useProjectDraft } from "../composables/useProjectDraft";
import DraftStatus from "../components/DraftStatus.vue";
import { logout as clearSession } from "../auth";

const POLL_MS = 1800;
const MAX_SELECTED = 8;

const route = useRoute();
const router = useRouter();
const message = useMessage();
const pid = computed(() => String(route.params.pid || ""));

const snapshot = ref(null);
// 每个镜头选 1 张：{ shot_index: candidate_id }
const selectedByShot = ref({});
const brokenIds = ref([]);
const confirming = ref(false);
const refreshing = ref(false);
const previewOpen = ref(false);
const previewCandidate = ref(null);
const uploadingShot = ref(null); // 正在上传的镜头 shot_index
const quickGenerating = ref(false);
const seeded = ref(false);
let timer = null;
let ticking = false;
let notifiedNetworkError = false;

const status = computed(() => snapshot.value?.status || "loading");
const requestData = computed(() => snapshot.value?.request || {});
const isQuickMode = computed(() => requestData.value?.mode === "quick");

const shotWishlist = computed(() => snapshot.value?.shot_wishlist || []);
const candidates = computed(() => snapshot.value?.candidates || []);
const candidateById = computed(() =>
  Object.fromEntries(candidates.value.map((c) => [c.candidate_id, c])),
);

// 按镜头分组：镜头需求 + 它的候选图（含手动上传的，upload 也带 shot_index）
const groupedShots = computed(() =>
  shotWishlist.value.map((shot) => ({
    shot,
    candidates: candidates.value.filter(
      (c) => c.shot_index === shot.shot_index,
    ),
  })),
);

const selectedCount = computed(() => Object.keys(selectedByShot.value).length);
const maxSelected = computed(
  () => snapshot.value?.max_selected ?? MAX_SELECTED,
);
const totalShots = computed(() => shotWishlist.value.length);

const phase = computed(() => {
  if (!snapshot.value) return "loading";
  if (status.value === "searching_references") return "searching";
  if (status.value === "waiting_reference_confirm") return "selecting";
  if (
    [
      "analyzing_references",
      "copywriting",
      "waiting_confirm",
      "plan_confirmed",
      "storyboarding",
      "waiting_quick_storyboard",
      "waiting_storyboard_confirm",
      "generating",
      "completed",
    ].includes(status.value)
  ) {
    return "processing";
  }
  if (status.value === "failed") return "failed";
  return "other";
});

function stopPolling() {
  if (timer) {
    clearTimeout(timer);
    timer = null;
  }
}
function schedulePolling() {
  stopPolling();
  timer = setTimeout(tick, POLL_MS);
}

function syncSelection() {
  const valid = new Set(candidates.value.map((c) => c.candidate_id));
  const cleaned = {};
  for (const [si, cid] of Object.entries(selectedByShot.value)) {
    if (valid.has(cid)) cleaned[si] = cid;
  }
  selectedByShot.value = cleaned;
}

function seedSelfProvided(data) {
  if (seeded.value || Object.keys(selectedByShot.value).length) return;
  const byShot = {};
  for (const c of data.candidates || []) {
    if (c.provider === "user" && c.shot_index != null) {
      byShot[c.shot_index] = c.candidate_id;
    }
  }
  if (!Object.keys(byShot).length) return;
  selectedByShot.value = byShot;
  seeded.value = true;
}

async function tick(options = {}) {
  if (ticking || !pid.value) return;
  ticking = true;
  if (options.manual) refreshing.value = true;
  try {
    const data = await getProjectReferences(pid.value);
    snapshot.value = data;
    if (!draftRestored) {
      const saved = referenceDraft.restore(data.draft);
      if (saved && saved.selectedByShot) {
        selectedByShot.value = saved.selectedByShot;
        seeded.value = true;
      }
      draftRestored = true;
    }
    seedSelfProvided(data);
    syncSelection();
    notifiedNetworkError = false;

    if (data.status === "waiting_confirm" || data.status === "plan_confirmed") {
      stopPolling();
      router.replace(`/plan/${pid.value}`);
      return;
    }
    if (
      [
        "storyboarding",
        "waiting_storyboard_confirm",
        "generating",
        "completed",
      ].includes(data.status)
    ) {
      stopPolling();
      router.replace(`/plan/${pid.value}/storyboard`);
      return;
    }
    if (
      ["searching_references", "analyzing_references", "copywriting"].includes(
        data.status,
      )
    ) {
      schedulePolling();
    } else {
      stopPolling();
    }
  } catch (error) {
    if (error.status === 404) {
      stopPolling();
      message.error("项目不存在或已失效");
      router.replace("/");
      return;
    }
    if (error.status === 401) {
      stopPolling();
      clearSession();
      message.error("登录已失效，请重新登录");
      router.replace("/login");
      return;
    }
    if (!notifiedNetworkError) {
      notifiedNetworkError = true;
      message.error(error.message || "获取参考图片失败，正在自动重试");
    }
    schedulePolling();
  } finally {
    ticking = false;
    refreshing.value = false;
  }
}

function isShotSelected(shotIndex, candidateId) {
  return selectedByShot.value[shotIndex] === candidateId;
}

function toggleShotImage(shotIndex, candidateId) {
  if (brokenIds.value.includes(candidateId)) return;
  const cur = selectedByShot.value[shotIndex];
  const next = { ...selectedByShot.value };
  if (cur === candidateId) {
    delete next[shotIndex];
  } else {
    next[shotIndex] = candidateId;
  }
  selectedByShot.value = next;
}

function markBroken(id) {
  if (!brokenIds.value.includes(id)) brokenIds.value = [...brokenIds.value, id];
  const next = { ...selectedByShot.value };
  for (const [si, cid] of Object.entries(next)) {
    if (cid === id) delete next[si];
  }
  selectedByShot.value = next;
}

// ── 上传到指定镜头 ──
const fileInput = ref(null);
const pendingUploadShot = ref(null);

function triggerUpload(shotIndex) {
  pendingUploadShot.value = shotIndex;
  fileInput.value?.click();
}

async function onFilesPicked(event) {
  const files = Array.from(event.target.files || []);
  event.target.value = "";
  const shotIndex = pendingUploadShot.value;
  if (!files.length || shotIndex == null) return;
  uploadingShot.value = shotIndex;
  try {
    await addReferenceSource(pid.value, { file: files[0], shotIndex });
    selectedByShot.value = {
      ...selectedByShot.value,
      [shotIndex]: `__uploading_${shotIndex}`,
    };
    seeded.value = true;
    await tick();
  } catch (e) {
    message.error(e.message || "上传失败");
  } finally {
    uploadingShot.value = null;
    pendingUploadShot.value = null;
  }
}

function openPreview(candidate) {
  previewCandidate.value = candidate;
  previewOpen.value = true;
}
function clearPreview() {
  previewCandidate.value = null;
}

async function confirmSelection() {
  if (!selectedCount.value) {
    message.warning("请至少为 1 个镜头选择图片");
    return;
  }
  confirming.value = true;
  try {
    await referenceDraft.flush();
    const shotReferences = Object.entries(selectedByShot.value)
      .filter(([, cid]) => !String(cid).startsWith("__uploading"))
      .map(([shotIndex, cid]) => ({
        shot_index: Number(shotIndex),
        reference_ids: [cid],
      }));
    if (!shotReferences.length) {
      message.warning("请等待图片上传完成后再确认");
      confirming.value = false;
      return;
    }
    const result = await confirmProjectReferences(pid.value, shotReferences);
    snapshot.value = {
      ...snapshot.value,
      status: result.status,
      progress: result.progress,
      message: "正在理解实景参考图",
    };
    message.success(`已提交 ${shotReferences.length} 个镜头的参考图`);
    schedulePolling();
  } catch (error) {
    message.error(error.message || "提交参考图失败");
  } finally {
    confirming.value = false;
  }
}

function restartFromWorkbench() {
  router.push("/");
}

async function handleQuickStoryboard() {
  if (!pid.value) return;
  quickGenerating.value = true;
  try {
    await createQuickStoryboard(pid.value);
    message.success("快速生成分镜已开始");
    schedulePolling();
  } catch (e) {
    message.error(e.message || "快速生成分镜失败");
    quickGenerating.value = false;
  }
}

const referenceDraft = useProjectDraft(pid, "references");
let draftRestored = false;
watch(
  selectedByShot,
  () => {
    if (draftRestored)
      referenceDraft.queue({ selectedByShot: selectedByShot.value });
  },
  { deep: true },
);

onMounted(() => {
  if (!pid.value) {
    router.replace("/");
    return;
  }
  tick();
});
onBeforeUnmount(stopPolling);
watch(pid, (nextPid, oldPid) => {
  if (nextPid && nextPid !== oldPid) {
    stopPolling();
    snapshot.value = null;
    selectedByShot.value = {};
    brokenIds.value = [];
    seeded.value = false;
    tick();
  }
});
</script>

<template>
  <div class="page">
    <div class="page-status">
      <DraftStatus
        :state="referenceDraft.state.value"
        @retry="referenceDraft.flush().catch((e) => message.error(e.message))"
      />
    </div>

    <main class="stage">
      <input
        ref="fileInput"
        type="file"
        accept="image/*"
        class="file-input"
        @change="onFilesPicked"
      />

      <section v-if="phase === 'loading'" class="card state-card">
        <div class="spin-ring"></div>
        <h2>正在读取项目</h2>
      </section>

      <section v-else-if="phase === 'searching'" class="card state-card">
        <div class="search-illustration" aria-hidden="true">
          <PhMagnifyingGlass :size="44" weight="light" />
        </div>
        <span class="state-badge">按镜头检索中</span>
        <h2>正在按镜头需求搜索实景图片</h2>
        <div class="bar-track">
          <span class="bar-fill searching-bar"></span>
        </div>
      </section>

      <template v-else-if="phase === 'selecting'">
        <section class="hero">
          <div>
            <span class="eyebrow">实景视觉校准</span>
            <h1>为每个镜头，挑一张最像的图</h1>
            <p>每个镜头一张图，顺序就是镜头顺序；可以点「+」上传自己的图</p>
          </div>
          <div class="place-card">
            <span>本次创作</span>
            <b
              ><PhMapPin class="ico-inline" /> {{ requestData.city }} ·
              {{ requestData.location }}</b
            >
            <small>{{ requestData.theme }} · {{ requestData.style }}</small>
          </div>
        </section>

        <div v-if="!totalShots" class="card empty-card">
          <b>还没有镜头规划</b>
          <p>可能是搜图阶段尚未完成，稍后刷新。</p>
          <NButton :loading="refreshing" @click="tick({ manual: true })"
            >刷新状态</NButton
          >
        </div>

        <section
          v-for="group in groupedShots"
          :key="group.shot.shot_index"
          class="shot-group"
        >
          <header class="shot-group-head">
            <span class="shot-no">镜头 {{ group.shot.shot_index }}</span>
            <div class="shot-meta">
              <b>{{ group.shot.subject }}</b>
              <small
                >{{ group.shot.time_of_day }} ·
                {{ group.shot.shot_size }}</small
              >
            </div>
            <span
              class="shot-picked"
              :class="{ on: selectedByShot[group.shot.shot_index] }"
            >
              <PhCheck
                v-if="selectedByShot[group.shot.shot_index]"
                :size="13"
                weight="bold"
              />
              {{ selectedByShot[group.shot.shot_index] ? "已选" : "未选" }}
            </span>
          </header>

          <div class="shot-grid">
            <article
              v-for="c in group.candidates"
              :key="c.candidate_id"
              class="image-card"
              :class="{
                selected: isShotSelected(group.shot.shot_index, c.candidate_id),
                broken: brokenIds.includes(c.candidate_id),
              }"
              @click="toggleShotImage(group.shot.shot_index, c.candidate_id)"
            >
              <div class="image-wrap">
                <img
                  v-if="!brokenIds.includes(c.candidate_id)"
                  :src="c.image_url"
                  :alt="c.title || '候选图'"
                  loading="lazy"
                  referrerpolicy="no-referrer"
                  @error="markBroken(c.candidate_id)"
                />
                <div v-else class="broken-placeholder">
                  <span>图片暂时无法预览</span>
                </div>
                <span class="check-mark" aria-hidden="true">
                  <PhCheck
                    v-if="isShotSelected(group.shot.shot_index, c.candidate_id)"
                    :size="14"
                    weight="bold"
                  />
                </span>
                <button
                  v-if="!brokenIds.includes(c.candidate_id)"
                  type="button"
                  class="zoom-button"
                  title="放大查看"
                  @click.stop="openPreview(c)"
                >
                  <span aria-hidden="true"></span>
                </button>
              </div>
              <div v-if="c.provider === 'user'" class="user-tag">我的图</div>
              <div v-else-if="c.provider === 'rag_library'" class="rag-tag">RAG 推荐</div>
            </article>

            <!-- 手动上传卡片，跟在本镜头返回图后面 -->
            <button
              type="button"
              class="upload-tile"
              :disabled="uploadingShot === group.shot.shot_index"
              @click="triggerUpload(group.shot.shot_index)"
            >
              <PhUploadSimple
                v-if="uploadingShot !== group.shot.shot_index"
                :size="22"
              />
              <span v-else class="mini-spin"></span>
              <span>{{
                uploadingShot === group.shot.shot_index
                  ? "上传中"
                  : "上传我的图"
              }}</span>
            </button>
          </div>
        </section>

        <div class="action-dock">
          <div class="action-copy">
            <b>已选 {{ selectedCount }}/{{ totalShots }} 个镜头</b>
          </div>
          <div class="action-buttons">
            <NButton size="large" @click="restartFromWorkbench"
              >返回修改</NButton
            >
            <NButton
              type="primary"
              size="large"
              :loading="confirming"
              :disabled="!selectedCount"
              @click="confirmSelection"
              >确认并继续<PhArrowRight :size="15" class="btn-ico"
            /></NButton>
          </div>
        </div>
      </template>

      <section v-else-if="phase === 'processing'" class="card processing-card">
        <div v-if="status !== 'waiting_quick_storyboard'" class="orbit" aria-hidden="true">
          <span class="orbit-core" role="img" aria-label="AI 正在思考"><PhGear /></span
          ><i v-for="n in 3" :key="n" :class="`orbit-dot dot-${n}`"></i>
        </div>
        <span class="state-badge">AI 处理中</span>
        <h2>{{ snapshot.message }}</h2>
        <p>正在根据确认的参考图整理视觉档案，随后生成创作方案</p>
        <div v-if="status !== 'waiting_quick_storyboard'" class="bar-track">
          <span class="bar-fill analyzing-bar"></span>
        </div>
        <NButton
          v-if="status === 'waiting_quick_storyboard'"
          type="primary"
          size="large"
          :loading="quickGenerating"
          @click="handleQuickStoryboard"
          >快速生成分镜</NButton
        >
      </section>

      <section
        v-else-if="phase === 'failed'"
        class="card state-card failed-card"
      >
        <div class="failed-icon">!</div>
        <span class="state-badge error">本次搜索未完成</span>
        <h2>没有拿到可用的实景图片</h2>
        <p>{{ snapshot.message }}</p>
        <div class="state-actions">
          <NButton
            :loading="refreshing"
            @click="
              retryProject(pid)
                .then(() => tick({ manual: true }))
                .catch((e) => message.error(e.message))
            "
            >重试当前步骤</NButton
          >
          <NButton type="primary" @click="restartFromWorkbench"
            >返回修改景点</NButton
          >
        </div>
      </section>

      <section v-else class="card state-card">
        <h2>项目正在进入下一阶段</h2>
        <p>{{ snapshot.message }}</p>
        <NButton type="primary" @click="router.push(`/plan/${pid}`)"
          >查看项目</NButton
        >
      </section>
    </main>

    <NModal
      v-model:show="previewOpen"
      :auto-focus="false"
      @after-leave="clearPreview"
    >
      <section v-if="previewCandidate" class="preview-shell">
        <button
          type="button"
          class="preview-close"
          aria-label="关闭大图"
          @click="previewOpen = false"
        >
          ×
        </button>
        <div class="preview-image-wrap">
          <img
            :src="previewCandidate.image_url"
            :alt="previewCandidate.title || '参考图大图'"
            referrerpolicy="no-referrer"
          />
        </div>
        <footer class="preview-footer">
          <NButton type="primary" size="large" @click="previewOpen = false"
            >关闭</NButton
          >
        </footer>
      </section>
    </NModal>
  </div>
</template>

<style scoped>
.page {
  min-height: 100vh;
  background:
    radial-gradient(
      circle at 8% 18%,
      var(--glow-primary-soft),
      transparent 26%
    ),
    radial-gradient(circle at 92% 8%, var(--glow-gold-faint), transparent 24%),
    var(--color-bg);
  color: var(--color-ink);
  font-family: var(--font-sans);
}
.stage {
  max-width: 1160px;
  min-height: calc(100vh - 150px);
  margin: 0 auto;
  padding: 30px 24px 90px;
}
.card {
  background: var(--card-glass);
  border: 1px solid var(--color-border);
  border-radius: 16px;
  box-shadow: var(--shadow-card);
}
.state-card,
.processing-card {
  min-height: 360px;
  padding: 54px 28px;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  text-align: center;
}
.state-card h2,
.processing-card h2 {
  margin: 14px 0 8px;
  font-family: var(--font-serif);
  font-size: 26px;
  color: var(--color-primary-deep);
}
.state-card p,
.processing-card p {
  max-width: 650px;
  color: var(--color-ink-sub);
  line-height: 1.7;
}
.state-badge,
.eyebrow {
  padding: 5px 11px;
  border: 1px solid var(--color-primary-light);
  border-radius: 99px;
  color: var(--color-primary);
  background: var(--color-primary-fade);
  font-size: 12px;
  font-weight: 700;
  letter-spacing: 0.08em;
}
.state-badge.error {
  color: var(--color-error);
  border-color: var(--color-error-border);
  background: var(--color-error-fade);
}
.spin-ring {
  width: 38px;
  height: 38px;
  border: 3px solid var(--color-primary-light);
  border-top-color: var(--color-primary);
  border-radius: 50%;
  animation: spin 0.85s linear infinite;
}
@keyframes spin {
  to {
    transform: rotate(360deg);
  }
}
.search-illustration,
.orbit {
  width: 92px;
  height: 92px;
  margin-bottom: 20px;
  display: grid;
  place-items: center;
  position: relative;
  color: var(--color-primary);
  border: 1px solid var(--color-primary-light);
  border-radius: 50%;
  background: var(--gradient-ring);
  box-shadow: 0 12px 35px var(--shadow-primary);
}
.search-illustration {
  color: var(--color-primary);
}
/* 「AI 处理中」的加载标识：中间齿轮 + 三颗金色小点绕圈 */
.orbit-core {
  width: 42px;
  height: 42px;
  display: grid;
  place-items: center;
  border-radius: 50%;
  color: var(--color-on-primary);
  background: var(--color-primary);
  font-family: var(--font-serif);
  font-size: 20px;
}
.orbit-dot {
  width: 9px;
  height: 9px;
  position: absolute;
  top: 50%;
  left: 50%;
  margin: -4.5px 0 0 -4.5px;
  border-radius: 50%;
  background: var(--color-gold);
  animation: orbit 2.2s linear infinite;
}
.dot-2 {
  animation-delay: -0.73s;
}
.dot-3 {
  animation-delay: -1.46s;
}
@keyframes orbit {
  from {
    transform: rotate(0deg) translateX(39px) rotate(0deg);
  }
  to {
    transform: rotate(360deg) translateX(39px) rotate(-360deg);
  }
}
.bar-track {
  width: min(460px, 90%);
  height: 7px;
  margin: 4px 0 15px;
  overflow: hidden;
  border-radius: 99px;
  background: var(--color-primary-light);
}
/* 标题下方没有小字的状态（如按镜头检索）也要留出呼吸感 */
.state-card .bar-track,
.processing-card .bar-track {
  margin-top: 14px;
}
.bar-fill {
  display: block;
  width: 42%;
  height: 100%;
  border-radius: inherit;
  background: var(--gradient-bar);
  animation: loading 1.6s ease-in-out infinite;
}
@keyframes loading {
  0%,
  100% {
    transform: translateX(-30%);
  }
  50% {
    transform: translateX(130%);
  }
}
.hero {
  margin: 10px 0 28px;
  display: flex;
  align-items: end;
  justify-content: space-between;
  gap: 36px;
}
.hero h1 {
  margin: 13px 0 10px;
  font-family: var(--font-serif);
  font-size: clamp(28px, 4vw, 40px);
  line-height: 1.22;
}
.hero p {
  color: var(--color-ink-sub);
  line-height: 1.75;
}
.place-card {
  min-width: 255px;
  padding: 18px 20px;
  display: flex;
  flex-direction: column;
  gap: 7px;
  border: 1px solid var(--color-gold-light);
  border-radius: 13px;
  background: var(--color-gold-fade);
}
.place-card span,
.place-card small {
  color: var(--color-ink-sub);
}
.place-card b {
  color: var(--color-gold-ink);
  font-size: 16px;
}
.ico-inline {
  vertical-align: -2px;
  margin-right: 3px;
}

/* ── 按镜头分组 ── */
.shot-group {
  margin-bottom: 22px;
  padding: 20px 22px;
  border: 1px solid var(--color-border);
  border-radius: 18px;
  background: var(--color-card);
  box-shadow: var(--shadow-soft);
}
.shot-group-head {
  display: flex;
  align-items: center;
  gap: 14px;
  margin-bottom: 16px;
}
.shot-no {
  flex-shrink: 0;
  padding: 6px 12px;
  border-radius: 99px;
  color: var(--color-primary);
  background: var(--color-primary-fade);
  border: 1px solid var(--color-primary-light);
  font-size: 13px;
  font-weight: 700;
}
.shot-meta {
  display: flex;
  flex-direction: column;
  gap: 2px;
}
.shot-meta b {
  font-size: 15px;
}
.shot-meta small {
  color: var(--color-ink-sub);
  font-size: 12.5px;
}
.shot-picked {
  margin-left: auto;
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 5px 10px;
  border-radius: 99px;
  font-size: 12px;
  color: var(--color-ink-muted);
  border: 1px solid var(--color-border);
}
.shot-picked.on {
  color: var(--color-primary);
  border-color: var(--color-primary-light);
  background: var(--color-primary-fade);
  font-weight: 700;
}

.shot-grid {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 17px;
}
.image-card {
  min-width: 0;
  /* 角标（我的图 / RAG 推荐）是 .image-wrap 的兄弟节点，用 absolute 定位，
     必须以卡片自身为参照系，否则会相对更外层元素定位、跑到页面上乱飘 */
  position: relative;
  overflow: hidden;
  border: 2px solid transparent;
  border-radius: 13px;
  background: var(--color-card);
  box-shadow: 0 4px 18px var(--shadow-soft);
  cursor: pointer;
  transition:
    transform 0.18s ease,
    border-color 0.18s ease,
    box-shadow 0.18s ease;
}
.image-card:hover {
  transform: translateY(-3px);
  box-shadow: var(--shadow-card-hover);
}
.image-card.selected {
  border-color: var(--color-primary);
  box-shadow:
    0 0 0 3px var(--shadow-primary),
    var(--shadow-card-hover);
}
.image-card.broken {
  cursor: default;
  opacity: 0.75;
}
.image-wrap {
  aspect-ratio: 4 / 3;
  position: relative;
  overflow: hidden;
  background: var(--media-placeholder);
}
.image-wrap img {
  width: 100%;
  height: 100%;
  display: block;
  object-fit: cover;
}
.broken-placeholder {
  width: 100%;
  height: 100%;
  display: grid;
  place-items: center;
  color: var(--color-ink-muted);
  font-size: 12px;
  text-align: center;
}
.check-mark {
  position: absolute;
  top: 10px;
  right: 10px;
  width: 27px;
  height: 27px;
  display: grid;
  place-items: center;
  color: var(--on-photo);
  border-radius: 99px;
  border: 1px solid var(--scrim-border);
  background: var(--scrim);
  backdrop-filter: blur(6px);
}
.selected .check-mark {
  border-color: var(--color-primary);
  background: var(--color-primary);
}
.zoom-button {
  width: 34px;
  height: 34px;
  position: absolute;
  right: 10px;
  bottom: 10px;
  display: grid;
  place-items: center;
  padding: 0;
  color: var(--on-photo);
  border: 1px solid var(--scrim-border);
  border-radius: 50%;
  background: var(--scrim);
  cursor: pointer;
}
.zoom-button:hover {
  background: var(--color-primary);
  transform: scale(1.06);
}
.zoom-button span {
  width: 12px;
  height: 12px;
  position: relative;
  display: block;
  border: 2px solid currentColor;
  border-radius: 50%;
}
.zoom-button span::after {
  content: "";
  width: 7px;
  position: absolute;
  right: -6px;
  bottom: -4px;
  border-top: 2px solid currentColor;
  transform: rotate(45deg);
  transform-origin: left center;
}
.user-tag {
  position: absolute;
  left: 8px;
  bottom: 8px;
  padding: 2px 8px;
  border-radius: 6px;
  background: rgba(0, 0, 0, 0.5);
  color: #fff;
  font-size: 11px;
}
/* RAG 从素材库召回的推荐图：左上角角标，和「我的图 / 千帆」区分开 */
.rag-tag {
  position: absolute;
  left: 8px;
  top: 8px;
  z-index: 2;
  pointer-events: none;
  padding: 3px 9px;
  border-radius: 7px;
  background: linear-gradient(110deg, var(--color-primary), var(--color-gold));
  color: #fff;
  font-size: 11px;
  font-weight: 600;
  box-shadow: 0 2px 8px var(--shadow-primary);
}

.upload-tile {
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 8px;
  /* 和候选图的 4:3 画框保持一致，避免上传卡片比图片高出一截 */
  aspect-ratio: 4 / 3;
  border: 2px dashed var(--border-dashed);
  border-radius: 12px;
  background: var(--surface-sunken);
  color: var(--color-ink-sub);
  cursor: pointer;
  font-size: 13px;
  transition:
    border-color 0.15s,
    color 0.15s;
}
.upload-tile:hover:not(:disabled) {
  border-color: var(--color-primary);
  color: var(--color-primary);
}
.upload-tile:disabled {
  cursor: wait;
  opacity: 0.7;
}
.mini-spin {
  width: 22px;
  height: 22px;
  border: 2px solid var(--color-primary-light);
  border-top-color: var(--color-primary);
  border-radius: 50%;
  animation: spin 0.8s linear infinite;
}
.file-input {
  display: none;
}

.action-dock {
  position: sticky;
  bottom: 16px;
  margin-top: 10px;
  padding: 16px 22px;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 16px;
  border: 1px solid var(--color-border);
  border-radius: 16px;
  background: var(--color-card);
  box-shadow: var(--shadow-card);
}
.action-copy {
  display: flex;
  flex-direction: column;
  gap: 4px;
}
.action-copy b {
  font-size: 15px;
}
.action-buttons {
  display: flex;
  gap: 12px;
}
.btn-ico {
  margin-left: 6px;
}

.empty-card {
  padding: 40px;
  text-align: center;
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 10px;
}
.failed-icon {
  width: 52px;
  height: 52px;
  display: grid;
  place-items: center;
  border-radius: 50%;
  background: var(--color-error-fade);
  color: var(--color-error);
  font-size: 26px;
  font-weight: 800;
}
.state-actions {
  display: flex;
  gap: 12px;
}

.preview-shell {
  position: relative;
  display: flex;
  flex-direction: column;
  align-items: center;
  max-width: 92vw;
}
.preview-close {
  position: absolute;
  top: 8px;
  right: 8px;
  width: 34px;
  height: 34px;
  border: none;
  border-radius: 50%;
  background: rgba(0, 0, 0, 0.5);
  color: #fff;
  font-size: 20px;
  cursor: pointer;
  z-index: 2;
}
/* 大图直接按视口缩放，整张完整显示，不再出现内部滚动条 */
.preview-image-wrap {
  display: flex;
  align-items: center;
  justify-content: center;
  max-width: 92vw;
}
.preview-image-wrap img {
  width: auto;
  height: auto;
  max-width: 92vw;
  max-height: 78vh;
  display: block;
  object-fit: contain;
  border-radius: 12px;
}
.preview-footer {
  padding: 14px 0 0;
  display: flex;
  justify-content: flex-end;
  align-self: stretch;
}

@media (max-width: 800px) {
  .stage {
    padding: 20px 14px 90px;
  }
  .hero {
    flex-direction: column;
    align-items: start;
  }
  .place-card {
    min-width: 0;
    width: 100%;
  }
  .action-dock {
    flex-direction: column;
    align-items: stretch;
  }
  .action-buttons {
    justify-content: flex-end;
  }
  .shot-grid {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
}
@media (max-width: 480px) {
  .shot-grid {
    grid-template-columns: 1fr;
  }
}
</style>
