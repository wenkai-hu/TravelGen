<script setup>
import { computed, onMounted, onBeforeUnmount, ref, watch } from "vue";
import { useRoute, useRouter } from "vue-router";
import {
  NButton,
  NInput,
  NModal,
  NPopconfirm,
  NSelect,
  NSkeleton,
  useMessage,
} from "naive-ui";
import {
  PhFilmStrip,
  PhWaveform,
  PhImage,
  PhMagnifyingGlass,
  PhArrowUpRight,
  PhDownloadSimple,
  PhPencilSimple,
  PhTrash,
  PhFolderOpen,
  PhUploadSimple,
  PhStack,
  PhCheck,
  PhCheckSquare,
} from "@phosphor-icons/vue";
import CollectionShell from "../components/CollectionShell.vue";
import {
  getLibraryVideos,
  getLibraryVoices,
  getLibraryImages,
  uploadLibraryImages,
  importLibraryImages,
  updateLibraryImage,
  retagLibraryImage,
  deleteLibraryImage,
  deleteLibraryImages,
  downloadLibraryImage,
  downloadLibraryImagesArchive,
  renameLibraryVoice,
  deleteLibraryVoice,
  downloadLibraryAsset,
  listProjects,
  selectVoice,
} from "../api";
import { logout } from "../auth";

const router = useRouter(),
  route = useRoute(),
  message = useMessage();
const tab = ref(
    ["videos", "voices", "images"].includes(route.query.tab)
      ? route.query.tab
      : "videos",
  ),
  groups = ref([]),
  voices = ref([]),
  images = ref([]),
  loading = ref(true),
  error = ref(""),
  search = ref(""),
  latestOnly = ref(false),
  imageSource = ref("all");
const renaming = ref(null),
  name = ref(""),
  busy = ref(false),
  using = ref(null),
  projectId = ref(null),
  projectOptions = ref([]);
// 图片素材库：按来源分档（个人上传 / 机构图库 / 千帆选中 / 系统预置）+ 上传/导入弹窗
// 注：partner 是库里存的值，展示层统一叫「机构图库」——突出文旅局、景区、摄影机构等
// 单位把自有图库接入平台，由平台做 RAG 标引后供全站检索。
const SOURCE_LABELS = {
  manual: "手动上传",
  partner: "机构图库",
  qianfan: "千帆选中",
  system: "系统预置",
};
const imageSourceOptions = [
  { value: "all", label: "全部" },
  { value: "manual", label: "手动上传" },
  { value: "partner", label: "机构图库" },
  { value: "qianfan", label: "千帆选中" },
  { value: "system", label: "系统预置" },
];
// 空状态标题跟着来源走：选到某一档却没图时，直接说清「这里是空的」，
// 比清一色「没有找到相关图片」更有指向性（搜索无结果时仍用通用文案）。
const IMAGE_EMPTY_TITLES = {
  manual: "还没有手动上传的图片",
  partner: "还没有接入机构图库",
  qianfan: "项目里还没有千帆选中的图片",
  system: "系统预置图库暂时为空",
};
const uploadOpen = ref(false),
  uploadFiles = ref([]),
  uploading = ref(false),
  uploadInput = ref(null);
const importOpen = ref(false),
  importFiles = ref([]),
  importing = ref(false),
  importInput = ref(null);
const renamingImage = ref(null),
  imagePlace = ref(""),
  imageDesc = ref("");
// ── 图库多选：进「多选」后点卡片即勾选，批量下载 / 批量删除 ──
// selectedIds 只存 id，图片 12s 自动刷新时 id 不变，勾选不会被刷掉。
const selecting = ref(false),
  selectedIds = ref([]),
  bulkBusy = ref(""); // "" | "download" | "delete"
let timer;
const filteredGroups = computed(() =>
  groups.value.filter((g) =>
    g.name.toLowerCase().includes(search.value.toLowerCase()),
  ),
);
const filteredVoices = computed(() =>
  voices.value.filter((v) =>
    `${v.name} ${v.description}`
      .toLowerCase()
      .includes(search.value.toLowerCase()),
  ),
);
const filteredImages = computed(() => {
  const q = search.value.toLowerCase().trim();
  return images.value.filter((img) => {
    if (imageSource.value !== "all" && img.source !== imageSource.value)
      return false;
    if (!q) return true;
    // 按地点 / 描述 / 标签检索；文件名不再作为可检索元数据
    const hay = [
      img.description,
      (img.tags || []).join(" "),
      img.metadata?.place_name || "",
      img.metadata?.city || "",
      img.metadata?.owner_org || "",
    ]
      .join(" ")
      .toLowerCase();
    return (
      hay.includes(q) || q.split(/\s+/).some((kw) => kw && hay.includes(kw))
    );
  });
});
// 入口按钮跟着来源筛选走：选「手动上传」只留上传图片，选「机构图库」只留一键导入；
// 「千帆选中」「系统预置」是系统自动汇入的，不给按钮。这样空状态里不会同时摆两个
// 按钮让用户先猜哪个是自己要的。列表为空时按钮统一收进空状态卡片（工具栏不再重复
// 摆同一个入口），有图时入口留在右上角的工具栏里。
const imageActions = computed(() => ({
  upload: ["all", "manual"].includes(imageSource.value),
  import: ["all", "partner"].includes(imageSource.value),
}));
const imageEmptyTitle = computed(() =>
  search.value
    ? "没有找到相关图片"
    : IMAGE_EMPTY_TITLES[imageSource.value] || "把好照片，收进素材库",
);
// 勾选状态按 id 存，自动刷新（12s 一次）时只换数组、不换 id，勾选不会丢。
const selectedSet = computed(() => new Set(selectedIds.value));
const selectedImages = computed(() =>
  images.value.filter((img) => selectedSet.value.has(img.id)),
);
// 系统预置图是平台共享的，谁都不能删：删除按钮只对数自己的图生效
const deletableSelected = computed(() =>
  selectedImages.value.filter((img) => img.source !== "system"),
);
const allVisibleSelected = computed(
  () =>
    filteredImages.value.length > 0 &&
    filteredImages.value.every((img) => selectedSet.value.has(img.id)),
);
function isSelected(id) {
  return selectedSet.value.has(id);
}
function enterSelecting() {
  selecting.value = true;
  selectedIds.value = [];
}
function exitSelecting() {
  selecting.value = false;
  selectedIds.value = [];
}
function toggleSelected(id) {
  selectedIds.value = selectedSet.value.has(id)
    ? selectedIds.value.filter((item) => item !== id)
    : [...selectedIds.value, id];
}
function toggleSelectAll() {
  selectedIds.value = allVisibleSelected.value
    ? []
    : filteredImages.value.map((img) => img.id);
}
function onImageCardClick(img) {
  if (selecting.value) toggleSelected(img.id);
}
// 切换来源 / 改搜索词时清空勾选：避免「已选 3 张」里有 2 张已经不在眼前，
// 下载/删除却把它们一起算进去。
watch(search, () => {
  selectedIds.value = [];
});
function sourceLabel(img) {
  return SOURCE_LABELS[img.source] || img.source;
}
// 机构导入预览：按「所选文件夹下的第一层子目录」聚合，即每个景点几张图。
// 注意：所选文件夹自身的名字不算地点（可能叫 train_dataset / 素材库），
// 直接平铺在根目录的图片归到「未分组」，地点交给 VLM 识别。
const importGroups = computed(() => {
  const map = new Map();
  for (const f of importFiles.value) {
    const rel = String(f.webkitRelativePath || f.name).replace(/\\/g, "/");
    const dirs = rel.split("/").slice(0, -1); // 去掉文件名
    const place = dirs.length >= 2 ? dirs[1] : "未分组（根目录）";
    map.set(place, (map.get(place) || 0) + 1);
  }
  return [...map.entries()]
    .map(([name, count]) => ({ name, count }))
    .sort((a, b) => b.count - a.count);
});
// 是否所有图片都平铺在根目录（此时没有景点子目录可用）
const importIsFlat = computed(
  () =>
    importGroups.value.length === 1 &&
    importGroups.value[0].name.includes("未分组"),
);
// 同一镜头（kind + output_key）可能因为「重新生成」而有多条记录：
// 最新那条是当前版本，其余是历史版本。默认全部展示，历史版本单独打标签区分，
// 这样重新生成前的视频在素材库里也能看到、能下载对比。
const latestAssetIds = computed(() => {
  const newest = new Map();
  for (const g of groups.value) {
    for (const a of g.assets) {
      const key = `${g.project_id}|${a.kind}|${a.output_key}`;
      const prev = newest.get(key);
      if (!prev || new Date(a.created_at) > new Date(prev.created_at)) {
        newest.set(key, a.id);
      }
    }
  }
  return new Set(newest.values());
});
// 计数与渲染共用 items()，保证「视频 N」永远等于实际卡片数。
const videoCount = computed(() =>
  groups.value.reduce((sum, g) => sum + items(g).length, 0),
);
function date(v) {
  return new Date(v).toLocaleDateString("zh-CN");
}
function items(group) {
  const list = latestOnly.value
    ? group.assets.filter((a) => latestAssetIds.value.has(a.id))
    : group.assets;
  return [...list].sort(
    (a, b) =>
      Number(a.kind === "final_video") - Number(b.kind === "final_video") ||
      (a.metadata.shot_ids?.[0] || 0) - (b.metadata.shot_ids?.[0] || 0) ||
      (a.metadata.continuation_index || 1) -
        (b.metadata.continuation_index || 1) ||
      new Date(b.created_at) - new Date(a.created_at),
  );
}
function changeTab(value) {
  tab.value = value;
  search.value = "";
  selecting.value = false;
  selectedIds.value = [];
  router.replace({ query: { tab: value } });
}
async function load(silent = false) {
  if (!silent) loading.value = true;
  try {
    const [v, a, im] = await Promise.all([
      getLibraryVideos(),
      getLibraryVoices(),
      // 图片接口单独兜底：未部署/暂不可用时不影响视频与音色两个 Tab 的正常展示
      getLibraryImages().catch(() => ({ images: [] })),
    ]);
    groups.value = v.groups;
    voices.value = a.voices;
    images.value = im.images;
    error.value = "";
  } catch (e) {
    if (e.status === 401) {
      logout();
      router.replace("/login?redirect=/library");
    } else error.value = e.message;
  } finally {
    loading.value = false;
  }
}
async function openProject(group) {
  try {
    const p = (await listProjects()).projects.find(
      (p) => p.project_id === group.project_id,
    );
    if (p) router.push(p.resume_url);
    else message.warning("来源项目已删除，素材仍可使用");
  } catch (e) {
    message.error(e.message);
  }
}
async function download(asset, extension) {
  try {
    await downloadLibraryAsset(
      asset.id || asset.asset_id,
      `${asset.name}.${extension}`,
    );
  } catch (e) {
    message.error(e.message);
  }
}
function edit(v) {
  renaming.value = v;
  name.value = v.name;
}
async function saveName() {
  busy.value = true;
  try {
    await renameLibraryVoice(renaming.value.voice_id, name.value.trim());
    renaming.value = null;
    await load(true);
  } catch (e) {
    message.error(e.message);
  } finally {
    busy.value = false;
  }
}
async function remove(v) {
  try {
    await deleteLibraryVoice(v.voice_id);
    message.success("已从音色库移除，已有项目仍保留其参考音频");
    await load(true);
  } catch (e) {
    message.error(e.message);
  }
}
async function useVoice(v) {
  using.value = v;
  projectId.value = null;
  try {
    projectOptions.value = (await listProjects()).projects
      .filter(
        (p) =>
          p.shot_count > 0 && !["generating", "composing"].includes(p.status),
      )
      .map((p) => ({ label: p.name, value: p.project_id }));
  } catch (e) {
    message.error(e.message);
  }
}
async function applyVoice() {
  busy.value = true;
  try {
    await selectVoice(projectId.value, { voice_id: using.value.voice_id });
    using.value = null;
    message.success("音色已应用，可以继续创作");
    router.push(`/plan/${projectId.value}/storyboard`);
  } catch (e) {
    message.error(e.message);
  } finally {
    busy.value = false;
  }
}
function changeImageSource(value) {
  imageSource.value = value;
  selectedIds.value = [];
}
// ── 手动上传：多选、零输入（名称取文件名，地点/描述/标签交给 VLM）──
function openUpload() {
  uploadFiles.value = [];
  uploadOpen.value = true;
}
function closeUpload() {
  uploadOpen.value = false;
}
function onUploadPick(event) {
  const picked = Array.from(event.target.files || []).filter((f) =>
    f.type.startsWith("image/"),
  );
  event.target.value = "";
  uploadFiles.value = [...uploadFiles.value, ...picked];
}
function removeUploadFile(index) {
  uploadFiles.value = uploadFiles.value.filter((_, i) => i !== index);
}
async function submitUpload() {
  if (!uploadFiles.value.length) return;
  uploading.value = true;
  try {
    const result = await uploadLibraryImages(uploadFiles.value);
    const failed = result.failed?.length || 0;
    message.success(
      failed
        ? `已上传 ${result.uploaded.length} 张，${failed} 张失败；RAG 正在自动打标`
        : `已上传 ${result.uploaded.length} 张，RAG 正在自动识别与打标`,
    );
    closeUpload();
    await load(true);
  } catch (e) {
    message.error(e.message);
  } finally {
    uploading.value = false;
  }
}
// ── 机构图库接入：只能选整个文件夹，文件夹名即景点名 ──
function openImport() {
  importFiles.value = [];
  importOpen.value = true;
}
function closeImport() {
  importOpen.value = false;
}
function onImportPick(event) {
  const picked = Array.from(event.target.files || []).filter((f) =>
    f.type.startsWith("image/"),
  );
  event.target.value = "";
  importFiles.value = picked;
}
async function submitImport() {
  if (!importFiles.value.length) return;
  importing.value = true;
  try {
    const paths = importFiles.value.map((f) => f.webkitRelativePath || f.name);
    const result = await importLibraryImages(importFiles.value, paths);
    const failed = result.failed?.length || 0;
    const placeText = result.places?.length
      ? `，覆盖 ${result.places.length} 个地点`
      : "";
    message.success(
      failed
        ? `已导入 ${result.imported.length} 张${placeText}，${failed} 张失败`
        : `已导入 ${result.imported.length} 张图片${placeText}，RAG 正在自动标引`,
    );
    closeImport();
    await load(true);
  } catch (e) {
    message.error(e.message);
  } finally {
    importing.value = false;
  }
}
async function downloadImage(img) {
  const ext = (img.url?.match(/\.(jpe?g|png|webp)$/i) || [])[1] || "";
  // 下载文件名优先用地点（名称字段已不再对外展示）
  const base = img.metadata?.place_name || img.name || "图片";
  try {
    await downloadLibraryImage(img.id, ext ? `${base}.${ext}` : base);
  } catch (e) {
    message.error(e.message);
  }
}
// ── 编辑：地点 + 描述（VLM 认错或没认出来时手动纠正）──
function editImage(img) {
  renamingImage.value = img;
  imagePlace.value = img.metadata?.place_name || "";
  imageDesc.value = img.description || "";
}
async function saveImageEdit() {
  busy.value = true;
  try {
    const current = renamingImage.value;
    const patch = {};
    // 只提交真正变化过的字段，避免无意义覆盖 VLM 结果
    if (imagePlace.value.trim() !== (current.metadata?.place_name || ""))
      patch.place_name = imagePlace.value.trim();
    if (imageDesc.value.trim() !== (current.description || ""))
      patch.description = imageDesc.value.trim();
    if (!Object.keys(patch).length) {
      renamingImage.value = null;
      busy.value = false;
      return;
    }
    await updateLibraryImage(current.id, patch);
    renamingImage.value = null;
    await load(true);
  } catch (e) {
    message.error(e.message);
  } finally {
    busy.value = false;
  }
}
async function removeImage(img) {
  try {
    await deleteLibraryImage(img.id);
    message.success("已从图片素材库移除");
    await load(true);
  } catch (e) {
    message.error(e.message);
  }
}
// 打标中断/失败时手动重试（例如服务重启导致协程中断）
async function retagImage(img) {
  try {
    await retagLibraryImage(img.id);
    message.success("已重新提交分析，稍后刷新查看结果");
    await load(true);
  } catch (e) {
    message.error(e.message);
  }
}
// ── 批量下载：1 张走原单张下载，多张让后端打成 zip（浏览器不许连下多个文件）──
// 与后端 ImageIds 的 200 张上限保持一致：超了先提示分批，别等接口回 422。
const MAX_BATCH_IMAGES = 200;
async function downloadSelected() {
  const targets = selectedImages.value;
  if (!targets.length) return;
  if (targets.length > MAX_BATCH_IMAGES) {
    message.warning(`一次最多下载 ${MAX_BATCH_IMAGES} 张，请分批操作`);
    return;
  }
  bulkBusy.value = "download";
  try {
    if (targets.length === 1) {
      await downloadImage(targets[0]);
    } else {
      await downloadLibraryImagesArchive(
        targets.map((img) => img.id),
        `素材库图片-${targets.length}张.zip`,
      );
    }
    message.success(
      targets.length === 1
        ? "已开始下载图片"
        : `已开始下载 ${targets.length} 张图片（一个 zip 包）`,
    );
  } catch (e) {
    message.error(e.message);
  } finally {
    bulkBusy.value = "";
  }
}
// ── 批量删除：只删自己的图，系统预置图会跳过并在确认文案 / 结果里说明 ──
// 确认用 NPopconfirm（和卡片里的单张删除同一种交互）：对话框式的 dialog.warning
// 在当前 naive-ui 版本里 onPositiveClick 会被合并成数组而报错，别踩这个坑。
const deleteConfirmText = computed(() => {
  const total = selectedImages.value.length;
  const skipped = total - deletableSelected.value.length;
  return skipped
    ? `删除选中的 ${total} 张？其中 ${skipped} 张系统预置图由平台共享、不能删除，会跳过。已有项目里引用过的图不受影响。`
    : `删除选中的 ${total} 张图片？已有项目里引用过的图不受影响。`;
});
async function removeSelected() {
  const targets = deletableSelected.value;
  if (!targets.length) {
    message.warning("系统预置图片由平台共享，不能删除");
    return;
  }
  if (targets.length > MAX_BATCH_IMAGES) {
    message.warning(`一次最多删除 ${MAX_BATCH_IMAGES} 张，请分批操作`);
    return;
  }
  bulkBusy.value = "delete";
  try {
    const result = await deleteLibraryImages(targets.map((img) => img.id));
    const left = result.skipped?.length || 0;
    message.success(
      left
        ? `已删除 ${result.deleted.length} 张，${left} 张未删除`
        : `已删除 ${result.deleted.length} 张图片`,
    );
    selectedIds.value = [];
    if (!images.value.length) selecting.value = false;
    await load(true);
  } catch (e) {
    message.error(e.message);
  } finally {
    bulkBusy.value = "";
  }
}
function play(event) {
  document.querySelectorAll("audio,video").forEach((el) => {
    if (el !== event.target) el.pause();
  });
}
onMounted(() => {
  load();
  timer = setInterval(() => {
    if (!document.hidden) load(true);
  }, 12000);
});
onBeforeUnmount(() => clearInterval(timer));
</script>

<template>
  <CollectionShell active="library">
    <div class="collection-heading">
      <div>
        <span class="collection-eyebrow">MADE BY YOU, KEPT FOR YOU</span>
        <h1>我的素材</h1>
        <p>镜头与声音，在这里留存，也为下一次创作带来灵感。</p>
      </div>
      <!-- 「创作成果」只算视频 + 音色：图片库是素材基础设施（尤其系统预置图库），不是本人产出 -->
      <div class="library-summary">
        <strong>{{ videoCount + voices.length }}</strong
        ><span>份创作成果</span>
      </div>
    </div>
    <div class="library-tabs" role="tablist" aria-label="素材类型">
      <button
        role="tab"
        :aria-selected="tab === 'videos'"
        :class="{ active: tab === 'videos' }"
        @click="changeTab('videos')"
      >
        <PhFilmStrip :size="20" />视频<span>{{ videoCount }}</span></button
      ><button
        role="tab"
        :aria-selected="tab === 'voices'"
        :class="{ active: tab === 'voices' }"
        @click="changeTab('voices')"
      >
        <PhWaveform :size="20" />音色<span>{{ voices.length }}</span></button
      ><button
        role="tab"
        :aria-selected="tab === 'images'"
        :class="{ active: tab === 'images' }"
        @click="changeTab('images')"
      >
        <PhImage :size="20" />图库<span>{{ images.length }}</span>
      </button>
    </div>
    <div class="collection-toolbar">
      <div class="collection-muted">
        {{
          tab === "videos"
            ? "按项目分类整理 · 自动收录成品"
            : tab === "voices"
              ? "你的专属声音收藏 · 可在所有项目中复用"
              : "个人上传、机构图库接入与系统预置，统一做 RAG 标引后可语义检索"
        }}<label v-if="tab === 'videos'" class="library-history"
          ><input v-model="latestOnly" type="checkbox" />只看当前版本</label
        >
      </div>
      <div class="library-toolbar-actions">
        <template
          v-if="tab === 'images' && filteredImages.length && !selecting"
        >
          <NButton
            v-if="imageActions.upload"
            type="primary"
            :secondary="imageActions.import"
            @click="openUpload"
            ><template #icon><PhUploadSimple /></template>上传图片</NButton
          ><NButton
            v-if="imageActions.import"
            :type="imageActions.upload ? 'default' : 'primary'"
            @click="openImport"
            ><template #icon><PhStack /></template>一键导入</NButton
          ><NButton quaternary @click="enterSelecting"
            ><template #icon><PhCheckSquare /></template>多选</NButton
          >
        </template>
        <NInput
          v-model:value="search"
          class="collection-search"
          clearable
          :placeholder="
            tab === 'videos'
              ? '搜索来源项目'
              : tab === 'voices'
                ? '搜索音色名称或描述'
                : '搜索地点 / 标签 / 描述'
          "
          ><template #prefix><PhMagnifyingGlass /></template
        ></NInput>
      </div>
    </div>
    <div v-if="loading" class="collection-grid">
      <NSkeleton
        v-for="i in 3"
        :key="i"
        height="260px"
        style="border-radius: 14px"
      />
    </div>
    <div v-else-if="error" class="collection-empty">
      <h2>暂时没有读取到素材</h2>
      <p>{{ error }}</p>
      <NButton @click="load()">重新加载</NButton>
    </div>
    <template v-else-if="tab === 'videos'">
      <div v-if="!filteredGroups.length" class="collection-empty">
        <PhFilmStrip :size="48" weight="duotone" />
        <h2>{{ search ? "没有找到相关视频" : "第一个镜头，值得被收藏" }}</h2>
        <p>项目中成功生成的每个镜头和完整视频，都会自动出现在这里。</p>
        <NButton type="primary" @click="router.push('/projects')"
          >前往项目</NButton
        >
      </div>
      <section
        v-for="group in filteredGroups"
        :key="group.project_id"
        class="library-group"
      >
        <div class="library-group-heading">
          <div>
            <PhFolderOpen :size="21" />
            <h2>{{ group.name }}</h2>
            <span
              >{{ items(group).length }} 个视频<template
                v-if="latestOnly && group.assets.length > items(group).length"
                >（已隐藏
                {{ group.assets.length - items(group).length }}
                个历史版本）</template
              ></span
            >
          </div>
          <NButton
            v-if="!group.project_deleted"
            text
            type="primary"
            @click="openProject(group)"
            >进入项目<template #icon><PhArrowUpRight /></template></NButton
          ><span v-else class="collection-muted">来源项目已删除</span>
        </div>
        <div class="collection-grid">
          <article
            v-for="asset in items(group)"
            :key="asset.id"
            class="collection-card"
            :class="{ 'is-history': !latestAssetIds.has(asset.id) }"
          >
            <div class="library-video">
              <video
                v-if="asset.available"
                :src="asset.url"
                controls
                preload="metadata"
                playsinline
                @play="play"
              ></video>
              <div v-else class="library-missing">
                <PhFilmStrip :size="32" /><span>源文件暂不可用</span>
              </div>
              <span class="library-kind">{{
                asset.kind === "final_video" ? "成片" : "镜头"
              }}</span>
              <span
                v-if="!latestAssetIds.has(asset.id)"
                class="library-kind library-kind-history"
                >历史版本</span
              >
            </div>
            <div class="collection-card-body">
              <h3>{{ asset.name }}</h3>
              <p>
                <template v-if="asset.metadata.duration_s"
                  >{{ Number(asset.metadata.duration_s).toFixed(1) }}s · </template
                >{{ date(asset.created_at)
                }}<template v-if="asset.metadata.version">
                  · v{{ asset.metadata.version
                  }}<template v-if="asset.metadata.mix_version"
                    >.{{ asset.metadata.mix_version }}</template
                  ></template
                >
              </p>
              <div class="collection-card-actions">
                <span class="collection-muted">{{
                  !latestAssetIds.has(asset.id)
                    ? "历史版本 · 已被新版本替代"
                    : asset.kind === "final_video"
                      ? "完整旅途，已成片"
                      : "已保存到素材库"
                }}</span
                ><NButton
                  size="small"
                  quaternary
                  :disabled="!asset.available"
                  @click="download(asset, 'mp4')"
                  ><template #icon><PhDownloadSimple /></template>下载</NButton
                >
              </div>
            </div>
          </article>
        </div>
      </section>
    </template>
    <template v-else-if="tab === 'voices'">
      <div v-if="!filteredVoices.length" class="collection-empty">
        <PhWaveform :size="48" />
        <h2>{{ search ? "没有找到这个声音" : "为故事，收藏一个好声音" }}</h2>
        <p>
          在项目中生成自定义音色后，会自动保存到这里。以后创作可以直接选择使用。
        </p>
        <NButton type="primary" @click="router.push('/projects')"
          >前往项目生成音色</NButton
        >
      </div>
      <div v-else class="collection-grid">
        <article
          v-for="voice in filteredVoices"
          :key="voice.voice_id"
          class="collection-card voice-card"
        >
          <div class="voice-visual" aria-hidden="true">
            <PhWaveform :size="42" weight="light" /><span>VOICE</span>
          </div>
          <div class="collection-card-body">
            <h3 :title="voice.name">{{ voice.name }}</h3>
            <p class="voice-description">{{ voice.description }}</p>
            <audio
              v-if="voice.available"
              :src="voice.preview_url"
              controls
              preload="none"
              @play="play"
            ></audio>
            <p v-else class="collection-error">音频文件暂不可用</p>
            <div class="collection-muted">
              收藏于 {{ date(voice.created_at) }}
            </div>
            <div class="collection-card-actions">
              <NButton
                size="small"
                type="primary"
                secondary
                :disabled="!voice.available"
                @click="useVoice(voice)"
                >用于项目</NButton
              >
              <div class="voice-tools">
                <NButton
                  quaternary
                  circle
                  size="small"
                  aria-label="下载音色"
                  :disabled="!voice.available"
                  @click="download(voice, 'wav')"
                  ><template #icon><PhDownloadSimple /></template></NButton
                ><NButton
                  quaternary
                  circle
                  size="small"
                  aria-label="重命名音色"
                  @click="edit(voice)"
                  ><template #icon><PhPencilSimple /></template></NButton
                ><NPopconfirm @positive-click="remove(voice)"
                  ><template #trigger
                    ><NButton
                      quaternary
                      circle
                      size="small"
                      aria-label="删除音色"
                      ><template #icon
                        ><PhTrash /></template></NButton></template
                  >从音色库移除？已经使用它的项目不受影响。</NPopconfirm
                >
              </div>
            </div>
          </div>
        </article>
      </div>
    </template>
    <template v-else>
      <div class="image-source-filters" role="tablist" aria-label="图片来源">
        <button
          v-for="s in imageSourceOptions"
          :key="s.value"
          type="button"
          :class="{ active: imageSource === s.value }"
          @click="changeImageSource(s.value)"
        >
          {{ s.label }}
          <span>{{
            s.value === "all"
              ? images.length
              : images.filter((i) => i.source === s.value).length
          }}</span>
        </button>
      </div>
      <div v-if="selecting" class="image-select-bar">
        <span class="image-select-count"
          >已选 <strong>{{ selectedImages.length }}</strong> 张</span
        >
        <NButton size="small" quaternary @click="toggleSelectAll">{{
          allVisibleSelected ? "取消全选" : `全选 ${filteredImages.length} 张`
        }}</NButton>
        <span class="image-select-gap"></span>
        <NButton
          size="small"
          :disabled="!selectedImages.length"
          :loading="bulkBusy === 'download'"
          @click="downloadSelected"
          ><template #icon><PhDownloadSimple /></template>下载</NButton
        >
        <NPopconfirm
          :disabled="!deletableSelected.length"
          positive-text="删除"
          negative-text="取消"
          :positive-button-props="{ type: 'error' }"
          style="max-width: 340px"
          @positive-click="removeSelected"
        >
          <template #trigger>
            <NButton
              size="small"
              type="error"
              secondary
              :disabled="!deletableSelected.length"
              :loading="bulkBusy === 'delete'"
              :title="
                deletableSelected.length
                  ? ''
                  : '系统预置图片由平台共享，不能删除'
              "
              ><template #icon><PhTrash /></template>删除</NButton
            >
          </template>
          {{ deleteConfirmText }}
        </NPopconfirm>
        <NButton size="small" quaternary @click="exitSelecting"
          >退出多选</NButton
        >
      </div>
      <div v-if="!filteredImages.length" class="collection-empty image-empty">
        <span class="image-empty-icon"
          ><PhImage :size="28" weight="duotone"
        /></span>
        <h2>{{ imageEmptyTitle }}</h2>
        <p>上传到云端的图片会分析并装入知识库，用于 RAG 检索。</p>
        <div
          v-if="imageActions.upload || imageActions.import"
          class="image-empty-actions"
        >
          <NButton v-if="imageActions.upload" type="primary" @click="openUpload"
            ><template #icon><PhUploadSimple /></template>上传图片</NButton
          ><NButton
            v-if="imageActions.import"
            :type="imageActions.upload ? 'default' : 'primary'"
            :secondary="imageActions.upload"
            @click="openImport"
            ><template #icon><PhStack /></template>一键导入</NButton
          >
        </div>
      </div>
      <div v-else class="collection-grid">
        <article
          v-for="img in filteredImages"
          :key="img.id"
          class="collection-card image-card"
          :class="{
            'is-selecting': selecting,
            selected: selecting && isSelected(img.id),
          }"
          @click="onImageCardClick(img)"
        >
          <div class="image-thumb">
            <img
              v-if="img.available"
              :src="img.url"
              :alt="img.metadata?.place_name || img.description || '素材图片'"
              loading="lazy"
              referrerpolicy="no-referrer"
            />
            <div v-else class="library-missing">
              <PhImage :size="32" /><span>源文件暂不可用</span>
            </div>
            <span class="image-source-badge" :class="'src-' + img.source">{{
              sourceLabel(img)
            }}</span>
            <!-- 多选模式下的勾选圆点：整张卡片都可点，圆点只作状态提示 -->
            <span
              v-if="selecting"
              class="image-select-dot"
              :class="{ on: isSelected(img.id) }"
              aria-hidden="true"
            >
              <PhCheck v-if="isSelected(img.id)" :size="13" weight="bold" />
            </span>
          </div>
          <div class="collection-card-body">
            <!-- 标题直接用地名：识别到就显示景点，没识别到显示「地点未识别」，用户可点编辑补上 -->
            <h3
              :class="{ 'place-unknown': !img.metadata?.place_name }"
              :title="img.metadata?.place_name || '地点未识别'"
            >
              {{ img.metadata?.place_name || "地点未识别"
              }}<span
                v-if="img.metadata?.place_source === 'user_edited'"
                class="place-manual"
                >手动</span
              >
            </h3>
            <div class="image-tags">
              <span
                v-if="img.metadata?.analysis_status === 'pending'"
                class="tag tag-pending"
                >RAG 分析中…</span
              ><button
                v-else-if="
                  ['failed', 'unavailable'].includes(
                    img.metadata?.analysis_status,
                  )
                "
                type="button"
                class="tag tag-failed"
                :title="
                  img.metadata?.analysis_error || '分析未完成，点击重新分析'
                "
                @click.stop="retagImage(img)"
              >
                分析失败 · 重试</button
              ><span v-else-if="!(img.tags || []).length" class="tag tag-empty"
                >待分析</span
              ><template v-for="t in (img.tags || []).slice(0, 3)" :key="t"
                ><span class="tag">{{ t }}</span></template
              >
            </div>
            <p class="image-description">
              {{ img.description || "暂无描述" }}
            </p>
            <div class="collection-muted">
              收录于 {{ date(img.created_at) }}
            </div>
            <!-- 多选时收起单张操作，避免误点：要点就整张卡片切换勾选 -->
            <div v-if="!selecting" class="collection-card-actions">
              <NButton
                size="small"
                type="primary"
                secondary
                :disabled="!img.available"
                @click="downloadImage(img)"
                ><template #icon><PhDownloadSimple /></template>下载</NButton
              >
              <div class="voice-tools">
                <template v-if="img.source !== 'system'">
                  <NButton
                    quaternary
                    circle
                    size="small"
                    aria-label="编辑图片信息"
                    @click="editImage(img)"
                    ><template #icon><PhPencilSimple /></template></NButton
                  ><NPopconfirm @positive-click="removeImage(img)"
                    ><template #trigger
                      ><NButton
                        quaternary
                        circle
                        size="small"
                        aria-label="删除图片"
                        ><template #icon
                          ><PhTrash /></template></NButton></template
                    >从图片素材库移除？</NPopconfirm
                  >
                </template>
                <span
                  v-else
                  class="collection-muted"
                  title="系统预置图库，不可删除"
                  >系统预置</span
                >
              </div>
            </div>
          </div>
        </article>
      </div>
    </template>
    <NModal
      :show="!!renaming"
      preset="card"
      title="给音色起个名字"
      style="width: 420px; max-width: 90vw"
      @update:show="
        (v) => {
          if (!v) renaming = null;
        }
      "
      ><NInput v-model:value="name" maxlength="100" @keyup.enter="saveName" />
      <div class="collection-modal-actions">
        <NButton @click="renaming = null">取消</NButton
        ><NButton
          type="primary"
          :loading="busy"
          :disabled="!name.trim()"
          @click="saveName"
          >保存</NButton
        >
      </div></NModal
    >
    <NModal
      :show="!!using"
      preset="card"
      title="将音色用于项目"
      style="width: 440px; max-width: 90vw"
      @update:show="
        (v) => {
          if (!v) using = null;
        }
      "
      ><p>
        选择已经准备好分镜的项目。更换音色后，已有镜头需要重新生成才能使用新声音。
      </p>
      <NSelect
        v-model:value="projectId"
        :options="projectOptions"
        placeholder="选择项目"
      />
      <p v-if="!projectOptions.length" class="collection-muted">
        暂无可选项目，请先创建项目并完成分镜。
      </p>
      <div class="collection-modal-actions">
        <NButton @click="using = null">取消</NButton
        ><NButton
          type="primary"
          :disabled="!projectId"
          :loading="busy"
          @click="applyVoice"
          >使用并进入项目</NButton
        >
      </div></NModal
    >
    <input
      ref="uploadInput"
      type="file"
      accept="image/jpeg,image/png,image/webp"
      multiple
      class="file-input"
      @change="onUploadPick"
    />
    <input
      ref="importInput"
      type="file"
      webkitdirectory
      directory
      multiple
      accept="image/jpeg,image/png,image/webp"
      class="file-input"
      @change="onImportPick"
    />
    <NModal
      v-model:show="uploadOpen"
      preset="card"
      title="上传图片到素材库"
      style="width: 460px; max-width: 90vw"
      :auto-focus="false"
    >
      <p class="collection-muted">可选单张或多张图片</p>
      <div class="image-form">
        <button type="button" class="image-pick" @click="uploadInput?.click()">
          <PhUploadSimple :size="20" />
          <span>{{
            uploadFiles.length
              ? `已选 ${uploadFiles.length} 张，可继续添加`
              : "点击选择图片（可多选，JPG / PNG / WEBP）"
          }}</span>
        </button>
        <ul v-if="uploadFiles.length" class="pick-list">
          <li
            v-for="(f, i) in uploadFiles"
            :key="`${f.name}-${i}`"
            class="pick-row"
          >
            <span class="pick-name" :title="f.name">{{ f.name }}</span>
            <button
              type="button"
              class="pick-remove"
              aria-label="移除这张"
              @click="removeUploadFile(i)"
            >
              ✕
            </button>
          </li>
        </ul>
      </div>
      <div class="collection-modal-actions">
        <NButton @click="closeUpload">取消</NButton
        ><NButton
          type="primary"
          :loading="uploading"
          :disabled="!uploadFiles.length"
          @click="submitUpload"
          >上传 {{ uploadFiles.length || "" }}</NButton
        >
      </div>
    </NModal>
    <NModal
      v-model:show="importOpen"
      preset="card"
      title="接入机构图库"
      style="width: 480px; max-width: 90vw"
      :auto-focus="false"
    >
      <p class="collection-muted">请选择图库所在文件夹</p>
      <div class="image-form">
        <button type="button" class="image-pick" @click="importInput?.click()">
          <PhStack :size="20" />
          <span>{{
            importFiles.length
              ? `已选 ${importFiles.length} 张图片`
              : "点击选择整个文件夹"
          }}</span>
        </button>
        <p v-if="importIsFlat" class="import-hint">
          这批图片直接放在文件夹根目录，没有景点子目录。地点将由 RAG 自动识别；
          识别不出的会显示「地点未识别」，之后可逐张或手动补充。
        </p>
        <ul v-if="importGroups.length" class="pick-list">
          <li
            v-for="g in importGroups.slice(0, 12)"
            :key="g.name"
            class="pick-row"
          >
            <span class="pick-name" :title="g.name">{{ g.name }}</span>
            <span class="pick-count">{{ g.count }} 张</span>
          </li>
          <li v-if="importGroups.length > 12" class="pick-row pick-more">
            还有 {{ importGroups.length - 12 }} 个景点…
          </li>
        </ul>
      </div>
      <div class="collection-modal-actions">
        <NButton @click="closeImport">取消</NButton
        ><NButton
          type="primary"
          :loading="importing"
          :disabled="!importFiles.length"
          @click="submitImport"
          >接入 {{ importFiles.length || "" }} 张</NButton
        >
      </div>
    </NModal>
    <NModal
      :show="!!renamingImage"
      preset="card"
      title="编辑图片信息"
      style="width: 440px; max-width: 90vw"
      @update:show="
        (v) => {
          if (!v) renamingImage = null;
        }
      "
      ><div class="image-form">
        <NInput
          v-model:value="imagePlace"
          maxlength="100"
          placeholder="拍摄地点（未识别时留空，可在此手动填写）"
        />
        <NInput
          v-model:value="imageDesc"
          type="textarea"
          :autosize="{ minRows: 3, maxRows: 6 }"
          maxlength="2000"
          placeholder="描述"
        />
      </div>
      <div class="collection-modal-actions">
        <NButton @click="renamingImage = null">取消</NButton
        ><NButton type="primary" :loading="busy" @click="saveImageEdit"
          >保存</NButton
        >
      </div></NModal
    >
  </CollectionShell>
</template>

<style scoped>
.library-summary {
  flex-shrink: 0;
  white-space: nowrap;
  display: flex;
  flex-direction: column;
  align-items: flex-end;
  gap: 4px;
  color: var(--color-ink-muted);
  font-size: 12px;
}
.library-summary strong {
  font-size: 30px;
  font-weight: 500;
  color: var(--color-primary);
}
.library-tabs {
  display: flex;
  gap: 32px;
  border-bottom: 1px solid var(--color-border);
  margin-bottom: 24px;
}
.library-tabs button {
  display: flex;
  gap: 9px;
  align-items: center;
  border: 0;
  border-bottom: 2px solid transparent;
  padding: 0 2px 17px;
  margin-bottom: -1px;
  background: none;
  font: inherit;
  font-size: 15px;
  cursor: pointer;
  color: var(--color-ink-sub);
}
.library-tabs button.active {
  color: var(--color-primary);
  border-color: var(--color-primary);
  font-weight: 650;
}
.library-tabs button span {
  background: var(--color-primary-light);
  font-size: 11px;
  padding: 1px 7px;
  border-radius: 5px;
}
.library-history {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  margin-left: 18px;
  cursor: pointer;
}
.library-history input {
  accent-color: var(--color-primary);
}
.library-group {
  margin-bottom: 38px;
}
.library-group-heading {
  display: flex;
  align-items: center;
  justify-content: space-between;
  margin-bottom: 18px;
  gap: 16px;
}
.library-group-heading > div {
  display: flex;
  gap: 10px;
  align-items: center;
  min-width: 0;
  color: var(--color-primary);
}
.library-group-heading h2 {
  font-size: 17px;
  color: var(--color-ink);
  margin: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.library-group-heading span {
  font-size: 12px;
  color: var(--color-ink-muted);
  white-space: nowrap;
}
.library-video {
  position: relative;
  aspect-ratio: 16/10;
  background: var(--media-placeholder);
}
.library-video video {
  width: 100%;
  height: 100%;
  object-fit: contain;
}
.library-kind {
  position: absolute;
  top: 12px;
  left: 12px;
  pointer-events: none;
  font-size: 11px;
  background: var(--color-card);
  color: var(--color-primary);
  padding: 3px 8px;
  border-radius: 4px;
}
/* 历史版本（重新生成前的旧视频）：徽标移到右上，配色降一档，卡片本身仍可正常播放/下载 */
.library-kind-history {
  left: auto;
  right: 12px;
  color: var(--color-ink-sub);
}
.collection-card.is-history .library-video {
  opacity: 0.82;
}
.library-missing {
  height: 100%;
  display: flex;
  align-items: center;
  justify-content: center;
  flex-direction: column;
  gap: 8px;
  font-size: 12px;
  color: var(--color-ink-muted);
}
.voice-visual {
  height: 88px;
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 0 24px;
  background: linear-gradient(
    110deg,
    var(--color-primary-light),
    var(--color-gold-fade)
  );
  color: var(--color-primary);
}
.voice-visual span {
  letter-spacing: 4px;
  font-size: 10px;
}
.voice-description {
  min-height: 44px;
  line-height: 1.8;
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
  overflow: hidden;
}
.voice-card audio {
  display: block;
  width: 100%;
  height: 36px;
  margin: 18px 0 16px;
}
.voice-tools {
  display: flex;
  gap: 3px;
}
.library-toolbar-actions {
  display: flex;
  align-items: center;
  gap: 10px;
}
.image-source-filters {
  display: flex;
  gap: 8px;
  flex-wrap: wrap;
  margin-bottom: 22px;
}
.image-source-filters button {
  display: inline-flex;
  align-items: center;
  gap: 7px;
  border: 1px solid transparent;
  background: transparent;
  color: var(--color-ink-sub);
  padding: 8px 15px;
  border-radius: 8px;
  cursor: pointer;
  font: inherit;
  font-size: 13px;
}
.image-source-filters button.active {
  background: var(--color-card);
  border-color: var(--color-border);
  color: var(--color-primary);
  box-shadow: var(--shadow-soft);
  font-weight: 600;
}
.image-source-filters button span {
  background: var(--color-primary-light);
  font-size: 11px;
  padding: 1px 7px;
  border-radius: 5px;
}
/* ── 多选：顶部批量操作条 + 卡片右上角勾选圆点 ── */
.image-select-bar {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
  margin-bottom: 18px;
  padding: 8px 12px;
  border: 1px solid var(--color-primary-light);
  border-radius: 12px;
  background: var(--color-primary-fade);
}
.image-select-count {
  font-size: 13px;
  color: var(--color-ink-sub);
}
.image-select-count strong {
  margin: 0 2px;
  font-size: 16px;
  font-weight: 650;
  color: var(--color-primary);
}
.image-select-gap {
  flex: 1;
  min-width: 8px;
}
.image-card.is-selecting {
  cursor: pointer;
}
/* 选中态：主色描边 + 一圈淡青，勾选后一眼能看出哪几张会被操作 */
.image-card.is-selecting.selected {
  border-color: var(--color-primary);
  box-shadow: 0 0 0 2px var(--color-primary-light);
}
.image-select-dot {
  position: absolute;
  top: 10px;
  right: 10px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 22px;
  height: 22px;
  border-radius: 50%;
  pointer-events: none;
  color: transparent;
  background: rgba(255, 255, 255, 0.86);
  border: 1px solid var(--border-strong);
  box-shadow: var(--shadow-soft);
  backdrop-filter: blur(4px);
  transition:
    background 0.15s,
    border-color 0.15s;
}
.image-select-dot.on {
  color: var(--color-on-primary);
  background: var(--color-primary);
  border-color: var(--color-primary);
}
.image-thumb {
  position: relative;
  aspect-ratio: 4 / 3;
  overflow: hidden;
  background: var(--media-placeholder);
}
.image-thumb img {
  width: 100%;
  height: 100%;
  display: block;
  object-fit: cover;
}
.image-source-badge {
  position: absolute;
  top: 10px;
  left: 10px;
  pointer-events: none;
  font-size: 11px;
  color: var(--color-card);
  padding: 3px 8px;
  border-radius: 4px;
  background: rgba(20, 20, 24, 0.62);
  backdrop-filter: blur(4px);
}
.image-source-badge.src-manual {
  background: var(--color-primary);
}
.image-source-badge.src-partner {
  background: var(--color-gold-ink, #b8860b);
}
.image-source-badge.src-qianfan {
  background: #2563eb;
}
.image-source-badge.src-system {
  background: linear-gradient(110deg, #0f766e, #065f46);
}
.image-tags {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  margin: 0 0 10px;
}
.image-tags .tag {
  font-size: 11px;
  color: var(--color-ink-sub);
  background: var(--color-card-soft, var(--surface-sunken));
  border: 1px solid var(--color-border);
  padding: 2px 8px;
  border-radius: 99px;
  max-width: 120px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.image-tags .tag-pending {
  color: var(--color-primary);
  border-color: var(--color-primary-light);
  background: var(--color-primary-fade);
}
.image-tags .tag-empty {
  color: var(--color-ink-muted);
}
/* 打标失败 / 未完成：可点击重试 */
.image-tags .tag-failed {
  color: var(--color-error);
  border-color: var(--color-error-border, var(--color-border));
  background: var(--color-error-fade, transparent);
  cursor: pointer;
  font: inherit;
  font-size: 11px;
}
.image-tags .tag-failed:hover {
  border-color: var(--color-error);
}
.image-description {
  min-height: 40px;
  line-height: 1.7;
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
  overflow: hidden;
}
/* 卡片标题就是地点：识别到显示景点名，未识别时用弱化色提示可手动补 */
.image-card h3.place-unknown {
  color: var(--color-ink-muted);
  font-weight: 500;
}
/* 用户手动改过地点时的小标记 */
.place-manual {
  margin-left: 7px;
  padding: 1px 6px;
  border-radius: 4px;
  font-size: 10px;
  font-weight: 500;
  vertical-align: 2px;
  color: var(--color-primary);
  background: var(--color-primary-light);
}
/* 选择文件后的清单（上传多图 / 机构文件夹预览） */
.pick-list {
  list-style: none;
  margin: 0;
  padding: 0;
  max-height: 168px;
  overflow-y: auto;
  border: 1px solid var(--color-border);
  border-radius: 10px;
}
.pick-row {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 7px 12px;
  font-size: 12.5px;
  color: var(--color-ink-sub);
  border-bottom: 1px solid var(--color-border);
}
.pick-row:last-child {
  border-bottom: 0;
}
.pick-name {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.pick-count {
  flex-shrink: 0;
  font-size: 11px;
  color: var(--color-primary);
  background: var(--color-primary-light);
  padding: 1px 7px;
  border-radius: 5px;
}
.pick-more {
  color: var(--color-ink-muted);
  justify-content: center;
}
/* 平铺导入提示：说明地点将由 RAG 识别，避免用户以为漏填了字段 */
.import-hint {
  margin: 0;
  padding: 9px 12px;
  border-radius: 9px;
  font-size: 12px;
  line-height: 1.7;
  color: var(--color-ink-sub);
  background: var(--color-primary-fade, var(--surface-sunken));
  border: 1px solid var(--color-primary-light);
}
.pick-remove {
  flex-shrink: 0;
  border: 0;
  background: none;
  color: var(--color-ink-muted);
  cursor: pointer;
  font-size: 12px;
  padding: 2px 4px;
  border-radius: 4px;
}
.pick-remove:hover {
  color: var(--color-error);
  background: var(--color-error-fade);
}
/* 图片空状态：图标垫一层柔和的青绿底片，比裸图标更像「图库」；
   说明文字收窄到一行半，读起来不散；按钮只留当前来源该有的那一个。 */
.image-empty {
  min-height: 300px;
  padding: 40px 32px;
}
.image-empty-icon {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 64px;
  height: 64px;
  border-radius: 20px;
  color: var(--color-primary);
  background: var(--color-primary-fade);
  border: 1px solid var(--color-primary-light);
}
.image-empty h2 {
  margin: 2px 0 0;
}
.image-empty p {
  max-width: 420px;
  margin: 0;
}
.image-empty-actions {
  display: flex;
  flex-wrap: wrap;
  justify-content: center;
  gap: 12px;
  margin-top: 6px;
}
.image-form {
  display: flex;
  flex-direction: column;
  gap: 12px;
  margin-top: 12px;
}
.image-pick {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 18px 16px;
  border: 1px dashed var(--border-dashed);
  border-radius: 12px;
  background: var(--surface-sunken);
  color: var(--color-ink-sub);
  cursor: pointer;
  font: inherit;
  font-size: 13px;
  transition:
    border-color 0.15s,
    color 0.15s;
}
.image-pick:hover {
  border-color: var(--color-primary);
  color: var(--color-primary);
}
.file-input {
  display: none;
}
@media (max-width: 600px) {
  .library-history {
    margin: 10px 0 0;
    display: flex;
  }
  .library-group-heading h2 {
    max-width: 140px;
  }
  .library-group-heading span {
    display: none;
  }
  .library-toolbar-actions {
    flex-wrap: wrap;
    width: 100%;
  }
  .library-toolbar-actions .collection-search {
    max-width: 100%;
    flex: 1 1 100%;
  }
  /* 窄屏把「撑开右侧按钮」的占位去掉，让操作按钮自然换行，别挤出一行半 */
  .image-select-gap {
    display: none;
  }
}
</style>
