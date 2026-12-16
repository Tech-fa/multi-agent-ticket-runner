// map.php + map.js: the overview, architecture, tech stack, build path with the critical path, the item
// explorer (what an item builds on and what needs it) and the glossary.

import { useEffect, useMemo, useRef, useState, type MouseEvent } from 'react'
import { useQuery } from '@tanstack/react-query'
import { Link, useLocation, useNavigate, useParams } from 'react-router-dom'
import { api, messageOf } from '../api'
import { Shell } from '../components/Shell'
import { useTitle } from '../hooks'
import type { MapData, MapItem, MapOverview, MapRefsHolder } from '../types'

const STATUS_LABEL: Record<string, string> = { todo: 'to do', in_progress: 'in progress', in_review: 'in review', need_help: 'blocked', done: 'done' }

function slug(term: string): string {
  return 'g-' + term.toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-+|-+$/g, '')
}

function obj<T extends object>(value: unknown): T | null {
  return value !== null && typeof value === 'object' && !Array.isArray(value) ? (value as T) : null
}

function list<T>(value: unknown): T[] {
  return Array.isArray(value) ? (value as T[]) : []
}

export function MapPage() {
  const projectId = Number(useParams().id)
  const map = useQuery({
    queryKey: ['map', projectId],
    queryFn: () => api.get<MapData>(`/api/projects/${projectId}/map`),
  })
  useTitle('Map')

  return (
    <Shell projectId={projectId} section="map">
      <main className="map">
        {map.isPending && <p className="lede">Loading…</p>}
        {map.isError && <p className="banner" role="alert">{messageOf(map.error)}</p>}
        {map.data && (map.data.items.length === 0
          ? (
            <div>
              <h1>Map</h1>
              <p className="lede">No work items yet. Import a work items file on the <Link to={`/projects/${projectId}/board`}>board</Link>.</p>
            </div>
          )
          : <MapView data={map.data} projectId={projectId} />)}
      </main>
    </Shell>
  )
}

function MapView({ data, projectId }: { data: MapData; projectId: number }) {
  const items = useMemo(() => {
    const out: Record<string, MapItem> = {}
    for (const item of data.items) {
      out[item.id] = item
    }
    return out
  }, [data.items])
  const glossary = useMemo(() => {
    const out: Record<string, string> = {}
    for (const g of data.glossary) {
      out[g.term] = g.definition
    }
    return out
  }, [data.glossary])
  const critical = useMemo(() => new Set(data.critical), [data.critical])
  const location = useLocation()
  const navigate = useNavigate()
  const explore = useRef<HTMLElement>(null)
  const hashId = decodeURIComponent(location.hash.slice(1))
  const selected = items[hashId] ? hashId : (data.critical[0] ?? '')
  const [query, setQuery] = useState('')
  const [epic, setEpic] = useState('')
  const [glossQuery, setGlossQuery] = useState('')

  useEffect(() => {
    if (items[hashId]) {
      const reduce = window.matchMedia?.('(prefers-reduced-motion: reduce)').matches
      explore.current?.scrollIntoView({ behavior: reduce ? 'auto' : 'smooth', block: 'start' })
    } else if (hashId.startsWith('g-')) {
      document.getElementById(hashId)?.scrollIntoView({ block: 'center' })
    }
  }, [hashId, items])

  const select = (id: string) => navigate({ hash: '#' + encodeURIComponent(id) }, { replace: true })

  const ov: MapOverview = obj<MapOverview>(data.overview) ?? {}
  const arch = obj<NonNullable<MapOverview['architecture']>>(ov.architecture) ?? {}
  const mask = obj<NonNullable<MapOverview['masking_example']>>(ov.masking_example) ?? {}
  const stack = obj<NonNullable<MapData['tech_stack']>>(data.tech_stack)
  const external = obj<MapRefsHolder & { name?: string }>(arch.external)

  function renderRef(id: string, key?: string) {
    const item = items[id]
    if (!item) {
      return <span className="ref" key={key}>{id}</span>
    }
    return (
      <a
        key={key}
        className={'ref st-' + item.st}
        href={'#' + id}
        title={item.t}
        onClick={(e: MouseEvent) => { e.preventDefault(); select(id) }}
      >{id}</a>
    )
  }
  function renderRefs(refs: unknown) {
    const ids = list<string>(refs)
    return ids.length === 0 ? null : <span className="refs">{ids.map((r, i) => renderRef(String(r), String(i)))}</span>
  }

  const text = query.trim().toLowerCase()
  const dim = (i: MapItem) => {
    const hay = (i.id + ' ' + i.t + ' ' + i.s + ' ' + i.goal + ' ' + i.why + ' ' + i.pv).toLowerCase()
    return !((epic === '' || i.e === epic) && (text === '' || hay.includes(text)))
  }
  const sel = items[selected]
  const up = new Set(sel?.dep ?? [])
  const down = new Set(sel?.nb ?? [])

  function refList(ids: string[]) {
    if (ids.length === 0) {
      return <p className="muted">Nothing</p>
    }
    return (
      <ul>
        {ids.map((id) => (
          <li key={id}>
            {renderRef(id)} {items[id]?.t ?? ''}{' '}
            {items[id] && <span className={'st-text st-' + items[id].st}>({STATUS_LABEL[items[id].st] ?? items[id].st})</span>}
          </li>
        ))}
      </ul>
    )
  }

  const glossText = glossQuery.trim().toLowerCase()

  return (
    <>
      <section className="read">
        <p className="eyebrow">Backlog {data.version} · imported {data.imported_at.slice(0, 10)}</p>
        <h1>{data.project !== '' ? data.project : 'Backlog'}</h1>
        {ov.summary && <p className="lede">{ov.summary}</p>}
        <dl className="stats">
          <div><dt>Work items</dt><dd>{data.items.length}</dd></div>
          <div><dt>Done</dt><dd>{data.counts.done ?? 0}</dd></div>
          <div><dt>In progress</dt><dd>{data.counts.in_progress ?? 0}</dd></div>
          <div><dt>In review</dt><dd>{data.counts.in_review ?? 0}</dd></div>
          <div><dt>Blocked</dt><dd>{data.counts.need_help ?? 0}</dd></div>
          <div><dt>Engineer-days</dt><dd>{data.total_days_label}</dd></div>
          <div><dt>Critical path</dt><dd>{data.critical_days_label} days</dd></div>
        </dl>
      </section>

      {list<MapRefsHolder>(ov.commitments).length > 0 && (
        <section>
          <h2>Commitments</h2>
          <div className="commit">
            {list<MapRefsHolder>(ov.commitments).map((c, i) => (
              <div key={i}><h3>{c.title ?? ''}</h3><p>{c.text ?? ''}</p>{renderRefs(c.refs)}</div>
            ))}
          </div>
        </section>
      )}

      {list<MapRefsHolder>(ov.session_flow).length > 0 && (
        <section>
          <h2>One audit, end to end</h2>
          <ol className="flow">
            {list<MapRefsHolder>(ov.session_flow).map((step, i) => (
              <li key={i}><h3>{step.title ?? ''}</h3><p>{step.text ?? ''}</p>{renderRefs(step.refs)}</li>
            ))}
          </ol>
        </section>
      )}

      {list(arch.layers).length > 0 && (
        <section>
          <h2>Architecture</h2>
          {arch.boundary && <p className="read muted">{arch.boundary}</p>}
          <div className="arch-wrap">
            <div className="arch">
              <div className="zone">
                <span className="zlabel">Sandbox · trusted</span>
                {list<MapRefsHolder & { name?: string; kind?: string }>(arch.layers).map((layer, i) => (
                  <div key={i} className={'layer kind-' + (layer.kind ?? 'normal')}><b>{layer.name ?? ''}</b><span>{layer.text ?? ''}</span>{renderRefs(layer.refs)}</div>
                ))}
              </div>
              {external && (
                <div className="cloud"><b>{external.name ?? ''}</b><span>{external.text ?? ''}</span>{renderRefs(external.refs)}</div>
              )}
            </div>
          </div>
        </section>
      )}

      {stack && list(stack.choices).length > 0 && (
        <section>
          <h2>Tech stack</h2>
          {stack.note && <p className="read muted">{stack.note}</p>}
          <dl className="stack">
            {list<{ area?: string; choice?: string }>(stack.choices).map((c, i) => (
              <div key={i}><dt>{c.area ?? ''}</dt><dd>{c.choice ?? ''}</dd></div>
            ))}
          </dl>
        </section>
      )}

      {mask.before && (
        <section className="read">
          <h2>What masking does to one sentence</h2>
          <div className="mask">
            <p>{mask.before}</p>
            <p className="mask-step">↓ {mask.steps ?? ''}</p>
            <p className="mask-after">{mask.after ?? ''}</p>
          </div>
          {mask.note && <p>{mask.note}</p>}
        </section>
      )}

      <section>
        <h2>Build path</h2>
        {list(ov.phases).length > 0 && (
          <div className="phase-notes">
            {list<{ phase?: number; title?: string; text?: string }>(ov.phases).map((phase, i) => {
              const n = Number(phase.phase ?? 0)
              const inPhase = data.items.filter((it) => it.p === n)
              const done = inPhase.filter((it) => it.st === 'done').length
              return (
                <div className="phase-note" key={i}>
                  <span className="pn">Phase {n} · {done}/{inPhase.length} done</span>
                  <b>{phase.title ?? ''}</b>
                  <p>{phase.text ?? ''}</p>
                </div>
              )
            })}
          </div>
        )}
        <h3 className="cp-title">Critical path, {data.critical_days_label} days</h3>
        <p className="muted">The longest dependency chain. Nothing at its end can start earlier, however many people work in parallel.</p>
        <p className="cp">
          {data.critical.map((id, i) => (
            <span key={id} className="cp-step">
              {i > 0 && <span className="arrow">→</span>}
              {renderRef(id)} <span className="cp-name">{items[id]?.s ?? ''}</span>
            </span>
          ))}
        </p>
      </section>

      <section id="explore" ref={explore}>
        <h2>Explore the backlog</h2>
        <div className="tools">
          <label htmlFor="map-q" className="visually-hidden">Search work items</label>
          <input id="map-q" type="search" placeholder="Search titles, why and provides, for example vault, report, video" value={query} onChange={(e) => setQuery(e.target.value)} />
          <label htmlFor="map-epic" className="visually-hidden">Epic</label>
          <select id="map-epic" value={epic} onChange={(e) => setEpic(e.target.value)}>
            <option value="">All epics</option>
            {Object.entries(data.epics).map(([id, name]) => <option key={id} value={id}>{id + ' ' + name}</option>)}
          </select>
        </div>
        <p className="legend"><span className="lg lg-sel">selected</span><span className="lg lg-up">it builds on</span><span className="lg lg-down">needs it</span><span className="lg lg-done">done</span><span className="lg lg-crit">critical path</span></p>
        <div className="explorer">
          <div className="cols">
            {data.phase_numbers.map((n) => (
              <div className="col" key={n}>
                <h3>Phase {n}{data.phase_titles[String(n)] ? ' · ' + data.phase_titles[String(n)] : ''}</h3>
                {data.items.filter((it) => it.p === n).map((it) => {
                  const cls = ['item', 'st-' + it.st]
                  if (critical.has(it.id)) cls.push('crit')
                  if (it.id === selected) cls.push('sel')
                  if (up.has(it.id)) cls.push('up')
                  if (down.has(it.id)) cls.push('down')
                  if (dim(it)) cls.push('dim')
                  return (
                    <button type="button" key={it.id} className={cls.join(' ')} aria-pressed={it.id === selected} onClick={() => select(it.id)}>
                      <span className="iid">{it.id + ' · ' + it.e}</span>{it.s}
                    </button>
                  )
                })}
              </div>
            ))}
          </div>
          <aside className="panel" aria-live="polite">
            {sel ? (
              <>
                <p className="eyebrow">{sel.id} · Phase {sel.p}</p>
                <h3>{sel.t}</h3>
                <p className="tags">
                  {[sel.e + ' ' + (data.epics[sel.e] ?? ''), sel.pr, sel.d + ' days', sel.ac + ' acceptance criteria', STATUS_LABEL[sel.st] ?? sel.st].map((t, i) => (
                    <span key={i} className="tag">{t}</span>
                  ))}
                  {critical.has(sel.id) && <span className="tag tag-crit">critical path</span>}
                </p>
                <dl>
                  {sel.goal && <><dt>Goal</dt><dd>{sel.goal}</dd></>}
                  {sel.why && <><dt>Why</dt><dd>{sel.why}</dd></>}
                  {sel.pv && <><dt>Provides</dt><dd>{sel.pv}</dd></>}
                  <dt>Builds on</dt><dd>{refList(sel.dep)}</dd>
                  <dt>Needed by</dt><dd>{refList(sel.nb)}</dd>
                  {sel.terms.length > 0 && (
                    <>
                      <dt>Terms</dt>
                      <dd>
                        <span className="terms">
                          {sel.terms.map((t) => <a key={t} href={'#' + slug(t)} title={glossary[t] ?? ''} onClick={(e) => { e.preventDefault(); document.getElementById(slug(t))?.scrollIntoView({ block: 'center' }) }}>{t}</a>)}
                        </span>
                      </dd>
                    </>
                  )}
                </dl>
                <p className="muted">
                  Acceptance criteria and definition of done: <Link to={`/projects/${projectId}/board#card-${encodeURIComponent(sel.id)}`}>open the card</Link> or{' '}
                  <Link to={`/projects/${projectId}/board?edit=${encodeURIComponent(sel.id)}`}>edit it</Link>
                </p>
              </>
            ) : (
              <>
                <h3>Pick an item</h3>
                <p className="muted">Select any item to see why it exists, what it hands to later items, what it builds on and what needs it.</p>
              </>
            )}
          </aside>
        </div>
      </section>

      {data.glossary.length > 0 && (
        <section>
          <h2>Glossary</h2>
          <div className="tools">
            <label htmlFor="map-gq" className="visually-hidden">Filter the glossary</label>
            <input id="map-gq" type="search" placeholder="Filter terms" value={glossQuery} onChange={(e) => setGlossQuery(e.target.value)} />
          </div>
          <div className="gloss">
            {data.glossary.map((g) => (
              <div
                key={g.term}
                id={slug(g.term)}
                hidden={glossText !== '' && !(g.term + g.definition).toLowerCase().includes(glossText)}
              >
                <b>{g.term}</b><p>{g.definition}</p>
              </div>
            ))}
          </div>
        </section>
      )}
    </>
  )
}
