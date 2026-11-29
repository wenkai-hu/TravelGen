<script setup>
// 把 Agent 回复里的 Markdown 子集渲染成 HTML（安全：先转义再解析，见 utils/markdown.js）。
// 用 v-html 是因为内容已经在 renderMarkdown 里做过 HTML 转义，不会注入原始标签。
import { computed } from "vue";
import { renderMarkdown } from "../utils/markdown";

const props = defineProps({
  text: { type: String, default: "" },
});

const html = computed(() => renderMarkdown(props.text));
</script>

<template>
  <!-- eslint-disable-next-line vue/no-v-html -->
  <div class="md-body" v-html="html" />
</template>

<style scoped>
.md-body {
  color: var(--ink-primary);
  word-break: break-word;
}
/* v-html 内容不在 scoped 作用域里，样式统一用 :deep 命中 */
.md-body :deep(p) {
  margin: 0 0 8px;
}
.md-body :deep(p:last-child) {
  margin-bottom: 0;
}
.md-body :deep(strong) {
  font-weight: 700;
  color: var(--ink-primary);
}
.md-body :deep(em) {
  font-style: italic;
}
.md-body :deep(del) {
  opacity: 0.65;
}
.md-body :deep(code) {
  padding: 1px 5px;
  border-radius: 4px;
  background: var(--color-primary-fade);
  color: var(--color-primary-deep);
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  font-size: 0.92em;
}
.md-body :deep(.md-pre) {
  margin: 8px 0;
  padding: 10px 12px;
  border-radius: 8px;
  background: var(--color-primary-fade);
  overflow-x: auto;
}
.md-body :deep(.md-pre code) {
  padding: 0;
  background: transparent;
  color: inherit;
  font-size: 0.9em;
  line-height: 1.6;
}
.md-body :deep(h1),
.md-body :deep(h2),
.md-body :deep(h3),
.md-body :deep(h4),
.md-body :deep(h5),
.md-body :deep(h6) {
  margin: 12px 0 6px;
  font-weight: 700;
  line-height: 1.4;
}
.md-body :deep(h1:first-child),
.md-body :deep(h2:first-child),
.md-body :deep(h3:first-child),
.md-body :deep(h4:first-child) {
  margin-top: 0;
}
.md-body :deep(h1) {
  font-size: 1.3em;
}
.md-body :deep(h2) {
  font-size: 1.2em;
}
.md-body :deep(h3) {
  font-size: 1.1em;
}
.md-body :deep(h4) {
  font-size: 1.02em;
}
.md-body :deep(ul),
.md-body :deep(ol) {
  margin: 4px 0 8px;
  padding-left: 20px;
}
.md-body :deep(li) {
  margin: 2px 0;
}
.md-body :deep(blockquote) {
  margin: 8px 0;
  padding: 2px 0 2px 10px;
  border-left: 3px solid var(--color-primary-light);
  color: var(--ink-secondary);
}
.md-body :deep(hr) {
  margin: 12px 0;
  border: none;
  border-top: 1px solid var(--color-border);
}
.md-body :deep(a) {
  color: var(--color-primary);
  text-decoration: underline;
  text-underline-offset: 2px;
}
</style>
