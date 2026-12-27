// The project's Knowledge page: Markdown from the repository, read at the base branch.

import { useEffect, useMemo, useState, type MouseEvent } from 'react'
import { useQuery } from '@tanstack/react-query'
import { Link, useNavigate, useParams } from 'react-router-dom'
import { api, messageOf, seg } from '../api'
import { Shell } from '../components/Shell'
import { useNarrow, useTitle } from '../hooks'
import { pageMatches, renderKnowledgeMarkdown } from '../knowledgeMarkdown'
import type { KnowledgeList, KnowledgePage } from '../types'
import { useRun } from '../useRun'

const EMPTY_PAGES: KnowledgeList['pages'] = []

function when(iso: string): string {
  if (iso === '') {
    return 'not read yet'
  }
  const date = new Date(iso)
  return Number.isNaN(date.getTime()) ? iso : date.toLocaleString()
}

function pageHref(projectId: number, path: string): string {
  return `/projects/${projectId}/knowledge/${path.split('/').map(seg).join('/')}`
}

function editUrl(repo: string, branch: string, path: string): string {
  if (repo === '' || path === '') {
    return ''
  }
  return `https://github.com/${repo}/edit/${encodeURIComponent(branch)}/${path.split('/').map(encodeURIComponent).join('/')}`
}

export function KnowledgePage() {
  const projectId = Number(useParams().id)
  const splat = useParams()['*'] ?? ''
  const navigate = useNavigate()
  const narrow = useNarrow()
  const { run, busy } = useRun()
  const [query, setQuery] = useState('')
  const list = useQuery({
    queryKey: ['knowledge', projectId],
    queryFn: () => api.get<KnowledgeList>(`/api/projects/${projectId}/knowledge`),
  })
  const pages = list.data?.pages ?? EMPTY_PAGES
  const wanted = splat === '' ? (pages[0]?.path ?? '') : splat
  const selected = pages.find((p) => p.path === wanted) ?? pages.find((p) => p.path.endsWith('/' + wanted))
  const pagePath = selected?.path ?? wanted

  const page = useQuery({
    queryKey: ['knowledge-page', projectId, pagePath],
    queryFn: () => api.get<KnowledgePage>(`/api/projects/${projectId}/knowledge/${pagePath.split('/').map(seg).join('/')}`),
    enabled: pagePath !== '' && selected !== undefined,
  })

  const bodies = useQuery({
    queryKey: ['knowledge-search', projectId, pages.map((p) => p.path).join('|')],
    queryFn: async () => {
      const out: Record<string, string> = {}
      for (const item of pages) {
        const one = await api.get<KnowledgePage>(`/api/projects/${projectId}/knowledge/${item.path.split('/').map(seg).join('/')}`)
        out[item.path] = one.content
      }
      return out
    },
    enabled: pages.length > 0,
  })

  useTitle(list.data ? 'Knowledge' : '')

  useEffect(() => {
    if (splat === '' && pages[0] && !narrow) {
      navigate(pageHref(projectId, pages[0].path), { replace: true })
    }
  }, [splat, pages, projectId, navigate, narrow])

  const visible = useMemo(() => {
    const contents = bodies.data ?? {}
    return pages.filter((p) => pageMatches(p.title, contents[p.path] ?? '', query))
  }, [pages, bodies.data, query])

  const html = page.data
    ? renderKnowledgeMarkdown(page.data.content, {
        projectId,
        folder: list.data?.folder ?? 'docs/knowledge/',
        pagePath: page.data.path,
      })
    : ''

  const folder = list.data?.folder ?? 'docs/knowledge/'
  const empty = list.isSuccess && pages.length === 0
  const showList = !narrow || splat === ''
  const showPage = (!narrow || splat !== '') && !empty

  return (
    <Shell projectId={projectId} section="knowledge">
      <div className={'knowledge' + (narrow || empty ? ' knowledge-narrow' : '')}>
        {showList && (
          <aside className="knowledge-side">
            <h1>Knowledge</h1>
            <p className="hint">How this project behaves, from the Markdown files in <code>{folder}</code>.</p>
            <label className="knowledge-search">
              Search
              <input
                type="search"
                value={query}
                onChange={(e) => setQuery(e.target.value)}
                placeholder="Search all pages"
              />
            </label>
            {list.isPending && <p className="hint">Loading…</p>}
            {list.isError && <p className="error" role="alert">{messageOf(list.error)}</p>}
            {list.data?.missing_description && (
              <div className="banner">
                <p>Agents have no description of this project.</p>
                {list.data.can_add_ticket && (
                  <p>
                    <button type="button" disabled={busy} onClick={() => void run(() => api.post(`/api/projects/${projectId}/knowledge-ticket`))}>
                      Have an agent write down how this project works
                    </button>
                  </p>
                )}
              </div>
            )}
            {list.data && pages.length === 0 && (
              <div className="knowledge-empty">
                <p>These pages are for members to read how the project behaves without opening GitHub: which emails go out, what each status means, and who may do what.</p>
                <p>Add Markdown files under <code>{folder}</code>. A <code>README.md</code> there sets the order and titles of this list. For example:</p>
                <ul>
                  <li><code>{folder}README.md</code></li>
                  <li><code>{folder}notifications.md</code></li>
                  <li><code>{folder}tickets.md</code></li>
                  <li><code>{folder}permissions.md</code></li>
                </ul>
              </div>
            )}
            {pages.length > 0 && visible.length === 0 && <p className="hint">No page matches that search.</p>}
            <nav aria-label="Knowledge pages">
              <ul className="knowledge-list">
                {visible.map((item) => (
                  <li key={item.path}>
                    <Link to={pageHref(projectId, item.path)} aria-current={item.path === pagePath ? 'page' : undefined}>
                      {item.title}
                    </Link>
                  </li>
                ))}
              </ul>
            </nav>
            {list.data && (list.data.warnings.length > 0) && (
              <div className="knowledge-warnings">
                {list.data.warnings.map((w) => <p key={w} className="hint">{w}</p>)}
              </div>
            )}
            {list.data && (
              <p className="hint knowledge-meta">
                Read {when(list.data.fetched_at)}
                {list.data.commit !== '' ? ' from commit ' + list.data.commit.slice(0, 10) : ''}
              </p>
            )}
          </aside>
        )}
        {showPage && (
          <article className="knowledge-page">
            {narrow && splat !== '' && (
              <p><Link to={`/projects/${projectId}/knowledge`}>All pages</Link></p>
            )}
            {selected && (
              <header className="knowledge-page-head">
                <h2>{selected.title}</h2>
                {editUrl(list.data?.github_repo ?? '', list.data?.base_branch ?? 'main', selected.path) !== '' && (
                  <a href={editUrl(list.data?.github_repo ?? '', list.data?.base_branch ?? 'main', selected.path)} target="_blank" rel="noopener noreferrer">
                    Edit on GitHub
                  </a>
                )}
              </header>
            )}
            {page.isPending && selected && <p className="hint">Loading…</p>}
            {page.isError && <p className="error" role="alert">{messageOf(page.error)}</p>}
            {page.data && (
              <div
                className="knowledge-body"
                dangerouslySetInnerHTML={{ __html: html }}
                onClick={(event: MouseEvent<HTMLDivElement>) => {
                  const link = (event.target as HTMLElement).closest('a')
                  if (!(link instanceof HTMLAnchorElement)) {
                    return
                  }
                  const href = link.getAttribute('href') ?? ''
                  if (href.startsWith('/projects/')) {
                    event.preventDefault()
                    navigate(href)
                  }
                }}
              />
            )}
            {page.data && (
              <p className="hint knowledge-meta">
                Read {when(page.data.fetched_at)}
                {page.data.commit !== '' ? ' from commit ' + page.data.commit.slice(0, 10) : ''}
              </p>
            )}
          </article>
        )}
      </div>
    </Shell>
  )
}
