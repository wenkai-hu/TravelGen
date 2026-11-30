<script setup>
// 平台图片素材库选择器：给「更换镜头参考图」提供「从素材库选图」入口。
// 与「本机上传」是两个独立逻辑：这里只负责选一张库里的图，落盘/VLM/绑定交给后端。
import { computed, ref, watch } from "vue";
import { NButton, NInput, NModal, NSpin } from "naive-ui";
import { PhImage, PhMagnifyingGlass } from "@phosphor-icons/vue";
import { getLibraryImages } from "../api";

const props = defineProps({
  show: { type: Boolean, default: false },
  title: { type: String, default: "从素材库选择参考图" },
  // 正在应用的图片 id：请求期间禁用整个网格，避免连点触发多次换图
  busyId: { type: String, default: "" },
});
const emit = defineEmits(["update:show", "select"]);

const loading = ref(false);
const loadError = ref("");
const images = ref([]);
const query = ref("");

function haystack(img) {
  return [
    img.name,
    img.description,
    img.metadata?.place_name,
    img.metadata?.city,
    ...(img.tags || []),
  ]
    .filter(Boolean)
    .join(" ")
    .toLowerCase();
}

const filtered = computed(() => {
  const q = query.value.trim().toLowerCase();
  if (!q) return images.value;
  return images.value.filter((img) => haystack(img).includes(q));
});

async function load() {
  loading.value = true;
  loadError.value = "";
  try {
    const data = await getLibraryImages();
    // 源文件不可用的条目点了也用不了，直接过滤掉，避免用户白点一次
    images.value = (data?.images || []).filter((img) => img.available !== false);
  } catch (e) {
    loadError.value = e.message || "读取素材库失败";
    images.value = [];
  } finally {
    loading.value = false;
  }
}

// 每次打开都重新拉：用户可能刚在素材库上传过新图
watch(
  () => props.show,
  (show) => {
    if (show) {
      query.value = "";
      load();
    }
  },
);

function close() {
  emit("update:show", false);
}

function choose(img) {
  if (!img?.id || img.available === false) return;
  emit("select", img);
}
</script>

<template>
  <NModal
    :show="show"
    preset="card"
    :bordered="false"
    :title="title"
    style="width: min(920px, 92vw)"
    @update:show="emit('update:show', $event)"
  >
    <div class="library-picker">
      <NInput
        v-model:value="query"
        size="small"
        clearable
        placeholder="搜索地点 / 名称 / 标签，例如：西湖 秋景"
      >
        <template #prefix><PhMagnifyingGlass :size="13" /></template>
      </NInput>

      <div v-if="loading" class="library-picker-state">
        <NSpin size="small" />
        <span>正在读取素材库…</span>
      </div>
      <div v-else-if="loadError" class="library-picker-state error">
        <span>{{ loadError }}</span>
        <NButton size="tiny" @click="load">重试</NButton>
      </div>
      <div v-else-if="!filtered.length" class="library-picker-state">
        <PhImage :size="22" weight="duotone" />
        <span>{{
          query
            ? "没有匹配的素材图片"
            : "素材库里还没有可用图片，先去「素材库」上传吧"
        }}</span>
      </div>
      <div v-else class="library-picker-grid">
        <button
          v-for="img in filtered"
          :key="img.id"
          type="button"
          class="library-picker-card"
          :class="{ applying: busyId === img.id }"
          :disabled="!!busyId"
          :title="img.metadata?.place_name || img.name || '素材图片'"
          @click="choose(img)"
        >
          <img
            :src="img.url"
            :alt="img.metadata?.place_name || img.name || '素材图片'"
            loading="lazy"
            referrerpolicy="no-referrer"
          />
          <span class="library-picker-name">{{
            busyId === img.id
              ? "正在应用…"
              : img.metadata?.place_name || img.name || "未命名图片"
          }}</span>
        </button>
      </div>

      <p class="library-picker-hint">
        选中的图片会复制一份作为这个镜头的参考图（素材库原图不受影响），并自动重新生成该镜头。
      </p>
      <div class="library-picker-foot">
        <NButton size="small" @click="close">取消</NButton>
      </div>
    </div>
  </NModal>
</template>

<style scoped>
.library-picker {
  display: flex;
  flex-direction: column;
  gap: 10px;
}
.library-picker-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(118px, 1fr));
  gap: 8px;
  max-height: 52vh;
  overflow-y: auto;
  padding: 2px 4px 2px 2px;
}
.library-picker-card {
  display: flex;
  flex-direction: column;
  gap: 4px;
  padding: 4px;
  border: 1px solid var(--color-border);
  border-radius: 8px;
  background: var(--color-card);
  cursor: pointer;
  text-align: left;
  transition: border-color 0.15s, box-shadow 0.15s, transform 0.15s;
}
.library-picker-card:hover {
  border-color: var(--color-primary);
  box-shadow: 0 2px 10px rgba(0, 0, 0, 0.08);
  transform: translateY(-1px);
}
.library-picker-card:disabled {
  opacity: 0.65;
  cursor: progress;
  transform: none;
  box-shadow: none;
}
.library-picker-card.applying {
  opacity: 1;
  border-color: var(--color-primary);
}
.library-picker-card img {
  width: 100%;
  height: 78px;
  object-fit: cover;
  border-radius: 5px;
  background: var(--color-bg);
}
.library-picker-name {
  font-size: 11.5px;
  line-height: 1.4;
  color: var(--color-ink-sub);
  overflow: hidden;
  white-space: nowrap;
  text-overflow: ellipsis;
}
.library-picker-state {
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 8px;
  min-height: 160px;
  font-size: 12.5px;
  color: var(--color-ink-muted);
  text-align: center;
}
.library-picker-state.error {
  color: var(--color-gold-text, var(--color-ink-sub));
  flex-direction: column;
}
.library-picker-hint {
  margin: 0;
  font-size: 11.5px;
  line-height: 1.6;
  color: var(--color-ink-muted);
}
.library-picker-foot {
  display: flex;
  justify-content: flex-end;
}
</style>
