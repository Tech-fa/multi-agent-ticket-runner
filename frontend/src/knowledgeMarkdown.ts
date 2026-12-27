// Render repository Markdown for the Knowledge page. The files come from a repository other people can
// change: raw HTML is not parsed, scripts never run, links are only http(s) or in-board pages, and images
// from other servers are dropped.

import MarkdownIt from 'markdown-it'

const md = new MarkdownIt({ html: false, linkify: true, breaks: false })
// Parse every URL so javascript: and data: links can be stripped, instead of left as Markdown text.
md.validateLink = () => true

let current: KnowledgeRenderOptions = { projectId: 0, folder: 'docs/knowledge/', pagePath: '' }

const SAFE_LINK = /^(https?:)?\/\//i
const HAS_SCHEME = /^[a-zA-Z][a-zA-Z0-9+.-]*:/

export interface KnowledgeRenderOptions {
  projectId: number
  folder: string
  pagePath: string
}

function folderOf(folder: string): string {
  const trimmed = folder.replace(/^\/+|\/+$/g, '')
  return (trimmed === '' ? 'docs/knowledge' : trimmed) + '/'
}

function dirOf(path: string): string {
  const i = path.lastIndexOf('/')
  return i === -1 ? '' : path.slice(0, i + 1)
}

/** Resolve a relative href against the current page, as a repository path, or null if it walks out. */
export function resolveRepoPath(fromFile: string, href: string): string | null {
  const clean = href.split('#')[0].split('?')[0]
  if (clean === '' || clean.startsWith('/') || HAS_SCHEME.test(clean) || clean.startsWith('//')) {
    return null
  }
  const parts = (dirOf(fromFile) + clean).split('/')
  const out: string[] = []
  for (const part of parts) {
    if (part === '' || part === '.') {
      continue
    }
    if (part === '..') {
      if (out.length === 0) {
        return null
      }
      out.pop()
      continue
    }
    out.push(part)
  }
  return out.join('/')
}

export function inBoardHref(projectId: number, repoPath: string, hash: string): string {
  const encoded = repoPath.split('/').map(encodeURIComponent).join('/')
  return `/projects/${projectId}/knowledge/${encoded}${hash}`
}

function allowedHref(href: string, opts: KnowledgeRenderOptions): { href: string; board: boolean } | null {
  const raw = href.trim()
  if (raw === '' || raw.startsWith('#')) {
    return { href: raw === '' ? '#' : raw, board: true }
  }
  const lower = raw.toLowerCase()
  if (lower.startsWith('javascript:') || lower.startsWith('data:') || lower.startsWith('vbscript:')) {
    return null
  }
  if (SAFE_LINK.test(raw) || lower.startsWith('http://') || lower.startsWith('https://')) {
    if (lower.startsWith('http://') || lower.startsWith('https://')) {
      return { href: raw, board: false }
    }
    return null
  }
  if (HAS_SCHEME.test(raw) || raw.startsWith('//')) {
    return null
  }
  const hashAt = raw.indexOf('#')
  const hash = hashAt === -1 ? '' : raw.slice(hashAt)
  const resolved = resolveRepoPath(opts.pagePath, raw)
  const folder = folderOf(opts.folder)
  if (resolved !== null && resolved.startsWith(folder) && resolved.toLowerCase().endsWith('.md')) {
    return { href: inBoardHref(opts.projectId, resolved, hash), board: true }
  }
  return null
}

function allowedImage(src: string): boolean {
  const raw = src.trim()
  if (raw === '' || HAS_SCHEME.test(raw) || raw.startsWith('//') || raw.startsWith('/')) {
    return false
  }
  return true
}

md.renderer.rules.link_open = (tokens, idx, options, _env, self) => {
  const token = tokens[idx]
  const href = String(token.attrGet('href') ?? '')
  const allowed = allowedHref(href, current)
  if (allowed === null) {
    token.attrSet('href', '')
    token.attrJoin('class', 'knowledge-dead-link')
    token.attrSet('aria-disabled', 'true')
  } else {
    token.attrSet('href', allowed.href)
    if (!allowed.board) {
      token.attrSet('rel', 'noopener noreferrer')
      token.attrSet('target', '_blank')
    }
  }
  return self.renderToken(tokens, idx, options)
}

md.renderer.rules.image = (tokens, idx) => {
  const token = tokens[idx]
  const src = String(token.attrGet('src') ?? '')
  const alt = String(token.content || token.attrGet('alt') || '')
  if (!allowedImage(src)) {
    return alt === '' ? '' : `<span class="knowledge-image-alt">${md.utils.escapeHtml(alt)}</span>`
  }
  return `<img src="${md.utils.escapeHtml(src)}" alt="${md.utils.escapeHtml(alt)}">`
}

/** HTML for a knowledge page. Never includes a script, an event handler, or a javascript: URL. */
export function renderKnowledgeMarkdown(source: string, opts: KnowledgeRenderOptions): string {
  current = opts
  const html = md.render(source ?? '')
  return scrubHtml(html)
}

/** A last pass over the HTML: drop tags and attributes the Markdown renderer should never have produced. */
export function scrubHtml(html: string): string {
  return html
    .replace(/<script\b[\s\S]*?<\/script>/gi, '')
    .replace(/<\/?script\b[^>]*>/gi, '')
    .replace(/\son[a-z]+\s*=\s*("[^"]*"|'[^']*'|[^\s>]+)/gi, '')
    .replace(/\s(href|src)\s*=\s*(['"])\s*javascript:[\s\S]*?\2/gi, '')
    .replace(/\s(href|src)\s*=\s*javascript:[^\s>]+/gi, '')
}

export function pageMatches(title: string, content: string, query: string): boolean {
  const q = query.trim().toLowerCase()
  if (q === '') {
    return true
  }
  return title.toLowerCase().includes(q) || content.toLowerCase().includes(q)
}
