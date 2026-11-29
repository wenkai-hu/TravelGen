// 轻量 Markdown 渲染（安全子集，不引入第三方依赖、不解析原始 HTML）。
//
// 为什么自己写：Agent 的回复是模型自由生成的，直接 v-html 渲染原始 HTML 会有 XSS 风险；
// 引入 marked + DOMPurify 又要多两个依赖。这里只在「行内文本」阶段做 HTML 转义，
// 所以既能识别 > 引用这类块级语法，又不会把任何原始标签输出到页面上。
//
// 支持的语法：**粗体**、*斜体*、~~删除线~~、`行内代码`、```代码块```、
// # 标题、- / * / + 无序列表、1. 有序列表、> 引用、--- 分隔线、[文字](https://链接)

const ESCAPE_MAP = {
  '&': '&amp;',
  '<': '&lt;',
  '>': '&gt;',
  '"': '&quot;',
  "'": '&#39;',
}

export function escapeHtml(text) {
  return String(text ?? '').replace(/[&<>"']/g, (c) => ESCAPE_MAP[c])
}

// 行内语法：先转义 HTML，再解析强调/代码/链接。
// 行内代码先抽成占位符，避免里面的 * 被当成强调符号、也避免二次转义。
function renderInline(text) {
  const codes = []
  let out = escapeHtml(text).replace(/`([^`\n]+)`/g, (_, code) => {
    codes.push(code)
    return `\u0000C${codes.length - 1}\u0000`
  })
  out = out.replace(/\*\*([^*]+?)\*\*/g, '<strong>$1</strong>')
  out = out.replace(/__([^_]+?)__/g, '<strong>$1</strong>')
  out = out.replace(/~~([^~]+?)~~/g, '<del>$1</del>')
  // 斜体要在粗体之后处理，且两侧不能是 *，避免吃掉 ** 的残留
  out = out.replace(/(^|[^*])\*([^*\n]+?)\*(?!\*)/g, '$1<em>$2</em>')
  out = out.replace(
    /\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)/g,
    '<a href="$2" target="_blank" rel="noopener noreferrer">$1</a>',
  )
  out = out.replace(/\u0000C(\d+)\u0000/g, (_, i) => `<code>${codes[Number(i)]}</code>`)
  return out
}

const LIST_RE = /^\s*([-*+])\s+(.*)$/
const ORDERED_RE = /^\s*(\d+)[.)]\s+(.*)$/

export function renderMarkdown(source) {
  const lines = String(source ?? '').split('\n')
  const html = []
  let listType = '' // 'ul' | 'ol' | ''
  let paragraph = []

  const closeList = () => {
    if (listType) {
      html.push(`</${listType}>`)
      listType = ''
    }
  }
  const flushParagraph = () => {
    if (paragraph.length) {
      html.push(`<p>${paragraph.map(renderInline).join('<br>')}</p>`)
      paragraph = []
    }
  }
  const openList = (type) => {
    flushParagraph()
    if (listType !== type) {
      closeList()
      html.push(`<${type}>`)
      listType = type
    }
  }

  for (let i = 0; i < lines.length; i += 1) {
    const line = lines[i]

    // 代码块：整段原样输出（只做 HTML 转义），不做任何行内解析
    const fence = line.match(/^\s*```(.*)$/)
    if (fence) {
      flushParagraph()
      closeList()
      const lang = fence[1].trim()
      const body = []
      i += 1
      while (i < lines.length && !/^\s*```\s*$/.test(lines[i])) {
        body.push(lines[i])
        i += 1
      }
      const langAttr = /^[\w-]+$/.test(lang) ? ` class="lang-${lang}"` : ''
      html.push(`<pre class="md-pre"><code${langAttr}>${escapeHtml(body.join('\n'))}</code></pre>`)
      continue
    }

    if (!line.trim()) {
      flushParagraph()
      closeList()
      continue
    }

    if (/^\s*([-*_])\s*\1\s*\1[\s\1]*$/.test(line)) {
      flushParagraph()
      closeList()
      html.push('<hr>')
      continue
    }

    const heading = line.match(/^\s*(#{1,6})\s+(.*)$/)
    if (heading) {
      flushParagraph()
      closeList()
      const level = heading[1].length
      html.push(`<h${level}>${renderInline(heading[2].trim())}</h${level}>`)
      continue
    }

    const quote = line.match(/^\s*>\s?(.*)$/)
    if (quote) {
      flushParagraph()
      closeList()
      html.push(`<blockquote>${renderInline(quote[1])}</blockquote>`)
      continue
    }

    const bullet = line.match(LIST_RE)
    if (bullet) {
      openList('ul')
      html.push(`<li>${renderInline(bullet[2])}</li>`)
      continue
    }

    const ordered = line.match(ORDERED_RE)
    if (ordered) {
      openList('ol')
      html.push(`<li>${renderInline(ordered[2])}</li>`)
      continue
    }

    if (listType) {
      // 列表项的续行（缩进文本）：并入上一项，不另起段落
      html[html.length - 1] = html[html.length - 1].replace(
        /<\/li>$/,
        `<br>${renderInline(line.trim())}</li>`,
      )
      continue
    }

    paragraph.push(line.trim())
  }

  flushParagraph()
  closeList()
  return html.join('\n')
}
