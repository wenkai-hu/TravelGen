<script setup>
import { computed, onBeforeUnmount, onMounted, reactive, ref, watch } from "vue";
import { useRoute, useRouter } from "vue-router";
import { NButton, NInput, NSelect, useMessage } from "naive-ui";
import {
  PhArrowRight,
  PhFilmSlate,
  PhMapPin,
  PhPalette,
  PhSparkle,
} from "@phosphor-icons/vue";
import { getPlanBrief, getProject, updatePlanBrief } from "../api";
import { logout as clearSession } from "../auth";

const TIME_OPTIONS = ["清晨", "上午", "午后", "黄昏", "入夜"].map((v) => ({
  label: v,
  value: v,
}));
const SIZE_OPTIONS = ["大远景", "全景", "中景", "近景", "特写"].map((v) => ({
  label: v,
  value: v,
}));

const route = useRoute();
const router = useRouter();
const message = useMessage();
const pid = computed(() => String(route.params.pid || ""));

const brief = reactive({ outline: [], shots: [], style: {} });
// 风格描述通常不止一行：默认只占一行高，点开（聚焦）后按内容撑开，保持展开不回缩。
const styleOpen = reactive({ tone: false, people: false });
const status = ref("loading");
const progress = ref(0);
const loading = ref(false);
const saving = ref(false);
let timer = null;

const ready = computed(() => status.value === "waiting_brief_confirm");

// 大纲和镜头需求是相互呼应的两段结构，但用户不一定知道。
// 只在「值真的变了」时各提醒一次（点击/聚焦不触发），几秒后自动消失。
const outlineSig = computed(() =>
  brief.outline.map((o) => `${o.title ?? ""}\u0001${o.content ?? ""}`).join("\u0002"),
);
const shotsSig = computed(() =>
  brief.shots
    .map((s) => `${s.subject ?? ""}\u0001${s.time_of_day ?? ""}\u0001${s.shot_size ?? ""}`)
    .join("\u0002"),
);
let briefBaseline = null;
const reminded = { outline: false, shots: false };
watch(ready, (value) => {
  if (value) {
    briefBaseline = { outline: outlineSig.value, shots: shotsSig.value };
  }
});
watch([outlineSig, shotsSig], ([outline, shots]) => {
  if (!briefBaseline) return; // 初次加载 / 轮询回填不算用户修改
  if (outline !== briefBaseline.outline) {
    briefBaseline.outline = outline;
    if (!reminded.outline) {
      reminded.outline = true;
      message.warning("内容大纲已修改：记得检查镜头需求是否也要跟着调整", {
        duration: 5000,
      });
    }
  }
  if (shots !== briefBaseline.shots) {
    briefBaseline.shots = shots;
    if (!reminded.shots) {
      reminded.shots = true;
      message.warning("镜头需求已修改：记得检查内容大纲是否也要跟着调整", {
        duration: 5000,
      });
    }
  }
});

function stopPolling() {
  if (timer) {
    clearTimeout(timer);
    timer = null;
  }
}

async function load() {
  if (!pid.value) return;
  try {
    const data = await getPlanBrief(pid.value);
    status.value = data.status;
    progress.value = data.progress ?? 0;
    if (Array.isArray(data.outline)) brief.outline = data.outline.map((o) => ({ ...o }));
    if (Array.isArray(data.shots)) brief.shots = data.shots.map((s) => ({ ...s }));
    if (data.style) brief.style = { tone: data.style.tone || "", people: data.style.people || "" };

    if (data.status === "searching_references" || data.status === "waiting_reference_confirm") {
      stopPolling();
      router.replace(`/project/${pid.value}/references`);
      return;
    }
    if (data.status === "planning_brief") {
      timer = setTimeout(load, 1800);
    }
  } catch (e) {
    if (e.status === 401) {
      clearSession();
      message.error("登录已失效，请重新登录");
      router.replace("/login");
      return;
    }
    if (e.status === 404) {
      message.error("项目不存在或已失效");
      router.replace("/");
      return;
    }
    timer = setTimeout(load, 2200);
  }
}

function buildPatch(confirm) {
  return {
    outline: brief.outline.map((o, i) => ({
      index: i,
      section: o.section,
      title: o.title,
      content: o.content,
      duration_s: o.duration_s,
    })),
    shots: brief.shots.map((s) => ({
      shot_index: s.shot_index,
      subject: s.subject,
      time_of_day: s.time_of_day,
      shot_size: s.shot_size,
    })),
    style: { tone: brief.style.tone, people: brief.style.people },
    confirm,
  };
}

async function saveAndSearch() {
  if (!ready.value) return;
  saving.value = true;
  try {
    await updatePlanBrief(pid.value, buildPatch(true));
    message.success("已按你的修改对齐，开始按镜头搜图");
    router.replace(`/project/${pid.value}/references`);
  } catch (e) {
    message.error(e.message || "保存失败");
  } finally {
    saving.value = false;
  }
}

async function saveOnly() {
  if (!ready.value) return;
  loading.value = true;
  try {
    await updatePlanBrief(pid.value, buildPatch(false));
    message.success("已保存，可继续调整");
  } catch (e) {
    message.error(e.message || "保存失败");
  } finally {
    loading.value = false;
  }
}

onMounted(load);
onBeforeUnmount(stopPolling);
</script>

<template>
  <div class="page">
    <main class="stage">
      <header class="head">
        <h1>你来敲定！<span class="gradient-text">视频的大纲</span></h1>
        <p>可自行调整 AI 设计好的方案</p>
      </header>

      <section v-if="status === 'planning_brief' || status === 'loading'" class="state-card">
        <div class="spin-ring"></div>
        <h2>正在生成创作方案</h2>
        <p>导演正在整理内容大纲、镜头需求与全片风格…</p>
      </section>

      <template v-else-if="ready">
        <section class="panel">
          <div class="panel-head">
            <span class="panel-ico"><PhFilmSlate /></span>
            <h2>内容大纲</h2>
          </div>
          <div v-for="(o, i) in brief.outline" :key="i" class="outline-item">
            <div class="outline-tag">{{ o.section || `第${i + 1}段` }} · {{ o.duration_s }}s</div>
            <NInput v-model:value="brief.outline[i].title" placeholder="小节名" class="mb" />
            <NInput
              v-model:value="brief.outline[i].content"
              type="textarea"
              :autosize="{ minRows: 1, maxRows: 3 }"
              placeholder="这段要讲什么"
            />
          </div>
        </section>

        <section class="panel">
          <div class="panel-head">
            <span class="panel-ico"><PhMapPin /></span>
            <h2>镜头需求</h2>
          </div>
          <div v-for="(s, i) in brief.shots" :key="s.shot_index" class="shot-item">
            <div class="shot-no">镜头 {{ s.shot_index }}</div>
            <NInput v-model:value="brief.shots[i].subject" placeholder="画面主体，如：西湖湖面与远山" class="mb" />
            <div class="shot-grid">
              <NSelect
                v-model:value="brief.shots[i].time_of_day"
                :options="TIME_OPTIONS"
                placeholder="时间"
              />
              <NSelect
                v-model:value="brief.shots[i].shot_size"
                :options="SIZE_OPTIONS"
                placeholder="景别"
              />
            </div>
          </div>
        </section>

        <section class="panel">
          <div class="panel-head">
            <span class="panel-ico"><PhPalette /></span>
            <h2>全片风格</h2>
          </div>
          <NInput
            v-model:value="brief.style.tone"
            class="style-field mb"
            :class="{ 'is-open': styleOpen.tone }"
            type="textarea"
            :autosize="{ minRows: 1, maxRows: 8 }"
            placeholder="色调，如：偏暖低饱和，轻胶片感"
            @focus="styleOpen.tone = true"
          />
          <NInput
            v-model:value="brief.style.people"
            class="style-field"
            :class="{ 'is-open': styleOpen.people }"
            type="textarea"
            :autosize="{ minRows: 1, maxRows: 8 }"
            placeholder="人物处理，如：可作背景，不做主角"
            @focus="styleOpen.people = true"
          />
        </section>

        <div class="actions">
          <NButton size="large" :loading="loading" :disabled="saving" @click="saveOnly">
            先保存
          </NButton>
          <NButton
            type="primary"
            size="large"
            :loading="saving"
            @click="saveAndSearch"
          >
            <template #icon><PhSparkle :size="16" /></template>
            确认并开始搜图
            <PhArrowRight :size="15" class="btn-ico" />
          </NButton>
        </div>
      </template>

      <section v-else class="state-card">
        <h2>项目正在进入下一阶段</h2>
        <p>{{ status }} · {{ progress }}</p>
        <NButton type="primary" @click="router.push(`/project/${pid}/references`)">
          查看选图
        </NButton>
      </section>
    </main>
  </div>
</template>

<style scoped>
.page {
  min-height: 100vh;
  background: var(--color-bg);
  color: var(--color-ink);
  font-family: var(--font-sans);
}
.stage {
  max-width: 880px;
  margin: 0 auto;
  padding: 40px 24px 80px;
}
.head {
  margin-bottom: 28px;
}
.head h1 {
  margin: 0 0 8px;
  font-family: var(--font-serif);
  font-size: clamp(26px, 4vw, 36px);
}
/* 渐变字沿用 styles/tokens.css 的全局 .gradient-text（--gradient-title），
   不要在这里另写一份：变量名写错会让文字变透明，看起来像没渲染。 */
.head p {
  color: var(--color-ink-sub);
  line-height: 1.7;
}
.state-card {
  padding: 60px 28px;
  display: flex;
  flex-direction: column;
  align-items: center;
  text-align: center;
  border: 1px solid var(--color-border);
  border-radius: 16px;
  background: var(--color-card);
}
.state-card h2 {
  margin: 14px 0 8px;
  font-family: var(--font-serif);
}
.state-card p {
  color: var(--color-ink-sub);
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
  to { transform: rotate(360deg); }
}
.panel {
  padding: 22px;
  margin-bottom: 18px;
  border: 1px solid var(--color-border);
  border-radius: 16px;
  background: var(--color-card);
}
.panel-head {
  display: flex;
  align-items: center;
  gap: 10px;
  margin-bottom: 18px;
}
.panel-ico {
  width: 34px;
  height: 34px;
  display: grid;
  place-items: center;
  color: var(--color-primary);
  border: 1px solid var(--color-primary-light);
  border-radius: 10px;
  background: var(--color-primary-fade);
}
.panel-head h2 {
  margin: 0;
  font-family: var(--font-serif);
  font-size: 18px;
}
.outline-item,
.shot-item {
  padding: 14px;
  margin-bottom: 12px;
  border: 1px dashed var(--color-border);
  border-radius: 12px;
  background: var(--surface-sunken);
}
.outline-tag,
.shot-no {
  margin-bottom: 10px;
  font-size: 12px;
  font-weight: 700;
  color: var(--color-primary);
}
.shot-grid {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 10px;
}
.mb {
  margin-bottom: 10px;
}
/* 全片风格的两个长文本：收起时只显示一行，点开（聚焦）后按内容完整展开。
   .n-input 的边框是 inset:0 的伪元素，夹住根节点高度即可得到完整的单行描边。 */
.style-field {
  max-height: 34px;
  overflow: hidden;
  transition: max-height 0.18s ease;
}
.style-field.is-open {
  max-height: 600px;
}
.actions {
  display: flex;
  justify-content: flex-end;
  gap: 12px;
}
.btn-ico {
  margin-left: 6px;
}
</style>
