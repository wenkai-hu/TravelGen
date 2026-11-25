<script setup>
// 全站页脚：品牌标语 + ICP 备案号。
// 备案号必须展示并链接到工信部备案管理系统（https://beian.miit.gov.cn/），
// 这是大陆服务器对外网站的合规要求。
const ICP_CODE = '浙ICP备2026102011号'
const ICP_URL = 'https://beian.miit.gov.cn/'
</script>

<template>
  <footer class="site-footer">
    <div class="site-footer-inner">
      <span class="site-footer-slogan">TravelGen · 面向浙江文旅的 AIGC 短视频生成系统</span>
      <a
        class="site-footer-beian"
        :href="ICP_URL"
        target="_blank"
        rel="noopener noreferrer"
      >{{ ICP_CODE }}</a>
    </div>
  </footer>
</template>

<style scoped>
.site-footer {
  border-top: 1px solid var(--color-border);
  background: var(--color-bg);
  font-family: var(--font-sans);
}
.site-footer-inner {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: center;
  gap: 6px 14px;
  padding: 18px 24px 22px;
  font-size: 12.5px;
  color: var(--color-ink-sub);
  text-align: center;
}
.site-footer-beian {
  color: var(--color-ink-sub);
  text-decoration: none;
  transition: color 0.15s;
}
.site-footer-beian:hover {
  color: var(--color-primary);
  text-decoration: underline;
}
.site-footer-beian:focus-visible {
  outline: 2px solid var(--color-primary);
  outline-offset: 2px;
  border-radius: 2px;
}
@media (max-width: 640px) {
  .site-footer-inner {
    flex-direction: column;
    gap: 4px;
    padding: 16px 16px 20px;
  }
}
</style>
