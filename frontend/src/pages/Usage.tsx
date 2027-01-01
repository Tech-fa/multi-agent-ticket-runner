// Token usage: what the agents spent, per user, project, agent, model and day. The server decides what each person
// sees (the admin everything, owners their projects, members their own runs plus their project's total).

import { useState } from 'react'
import { keepPreviousData, useQuery } from '@tanstack/react-query'
import { Link } from 'react-router-dom'
import { api, messageOf } from '../api'
import { BudgetLine } from '../components/Budget'
import { Avatar, Shell } from '../components/Shell'
import { Tile } from '../components/Tile'
import { useTitle } from '../hooks'
import { compactTokens as compact, full, notMeasured, tokenTotal, unmeasuredJobs } from '../numbers'
import type { UsageGroup, UsageGroupBy, UsageReport } from '../types'

type Period = '7' | '30' | '90' | 'custom'
const KINDS = ['implement', 'review', 'draft', 'merge'] as const
const TABS: [UsageGroupBy, string][] = [['user', 'People'], ['project', 'Projects'], ['agent', 'Agents'], ['model', 'Models'], ['kind', 'Job kinds']]

function utcDay(offsetDays = 0): string {
  const d = new Date()
  d.setUTCDate(d.getUTCDate() - offsetDays)
  return d.toISOString().slice(0, 10)
}

function money(n: number | null): string {
  return n === null ? '—' : 'USD ' + n.toFixed(2)
}

export function UsagePage() {
  useTitle('Usage')
  const [period, setPeriod] = useState<Period>('30')
  const [from, setFrom] = useState(utcDay(29))
  const [to, setTo] = useState(utcDay(0))
  const [projectId, setProjectId] = useState('')
  const [userId, setUserId] = useState('')
  const [kind, setKind] = useState('')
  const [tab, setTab] = useState<UsageGroupBy>('user')

  const range = period === 'custom' ? { from, to } : { from: utcDay(Number(period) - 1), to: utcDay(0) }
  const query = { ...range, project_id: projectId, user_id: userId, kind }
  const report = useQuery({
    queryKey: ['usage', query, tab],
    queryFn: () => api.get<UsageReport>('/api/usage', { ...query, group: tab }),
    placeholderData: keepPreviousData,
  })
  const days = useQuery({
    queryKey: ['usage', query, 'day'],
    queryFn: () => api.get<UsageReport>('/api/usage', { ...query, group: 'day' }),
    placeholderData: keepPreviousData,
  })
  const data = report.data
  const filters = data?.filters
  const totals = data?.totals

  return (
    <Shell section="usage">
      <main className="page usage-page">
        <h1>Usage</h1>
        {!(data && totals && totals.runs === 0) && (
          <p className="lede">
            Tokens the agents used on jobs, as <code>trun</code> measured them (or the agent reported them).
            {data?.scope === 'member' && ' You see your own runs, and your project’s total.'}
            {data?.scope === 'owner' && ' You see everyone’s runs in the projects you own, and your own elsewhere.'}
            {' '}Days are UTC.
          </p>
        )}
        <BudgetLine projectId={Number(projectId) || 0} />

        <form className="usage-filters" onSubmit={(e) => e.preventDefault()} aria-label="Filters">
          <label>Period
            <select value={period} onChange={(e) => setPeriod(e.target.value as Period)}>
              <option value="7">Last 7 days</option>
              <option value="30">Last 30 days</option>
              <option value="90">Last 90 days</option>
              <option value="custom">Custom</option>
            </select>
          </label>
          {period === 'custom' && (
            <>
              <label>From<input type="date" value={from} max={to} onChange={(e) => setFrom(e.target.value)} /></label>
              <label>To<input type="date" value={to} min={from} onChange={(e) => setTo(e.target.value)} /></label>
            </>
          )}
          {filters && filters.projects.length > 1 && (
            <label>Project
              <select value={projectId} onChange={(e) => setProjectId(e.target.value)}>
                <option value="">All projects</option>
                {filters.projects.map((p) => <option key={p.id} value={p.id}>{p.name}</option>)}
              </select>
            </label>
          )}
          {filters && filters.users.length > 0 && (
            <label>Person
              <select value={userId} onChange={(e) => setUserId(e.target.value)}>
                <option value="">Everyone</option>
                {filters.users.map((u) => <option key={u.id} value={u.id}>{u.login}</option>)}
              </select>
            </label>
          )}
          <label>Job kind
            <select value={kind} onChange={(e) => setKind(e.target.value)}>
              <option value="">All kinds</option>
              {KINDS.map((k) => <option key={k} value={k}>{k}</option>)}
            </select>
          </label>
        </form>

        {report.isError && <p className="error" role="alert">{messageOf(report.error)}</p>}
        {report.isPending && <p className="hint">Loading…</p>}

        {data && totals && totals.runs === 0 && (
          <p className="lede">No runs in this period. <Link to="/connect">Connect an agent</Link> to record token usage.</p>
        )}

        {data && totals && totals.runs > 0 && (
          <>
            <section className="stat-tiles" aria-label="Totals">
              <Tile
                label="Total tokens"
                value={notMeasured(totals) ? 'Not measured' : compact(totals.total)}
                title={tokenTotal(totals, full)}
                note={totals.unmeasured_runs > 0 ? 'Leaves out: ' + unmeasuredJobs(totals.unmeasured_runs) : undefined}
              />
              <Tile label="Runs" value={full(totals.runs)} />
              <Tile
                label="Tokens per merged ticket"
                value={data.tokens_per_merged_ticket === null ? '—' : compact(data.tokens_per_merged_ticket)}
                note={data.merged_tickets + ' merged ticket' + (data.merged_tickets === 1 ? '' : 's')}
              />
              <Tile
                label="Estimated cost"
                value={money(totals.cost_usd)}
                note={'API-price estimate (where the agent reported it): ' + totals.cost_known_runs + ' of ' + totals.runs + ' runs'}
              />
            </section>

            {data.project_totals.map((p) => (
              <p key={p.project_id} className="hint">
                {p.project_name}, everyone: <strong>{tokenTotal(p)}</strong>{notMeasured(p) ? '' : ' tokens'} over {full(p.runs)} runs.
              </p>
            ))}

            <SourceBreakdown totals={totals} />

            <section className="panel">
              <h2>Per day</h2>
              {days.isError && <p className="error" role="alert">{messageOf(days.error)}</p>}
              {days.data && <DayChart groups={days.data.groups} />}
            </section>

            <section className="panel">
              <h2 id="breakdown-title">Breakdown</h2>
              <div className="usage-tabs" role="tablist" aria-labelledby="breakdown-title" onKeyDown={(e) => {
                // Left and right arrows move between the tabs.
                const i = TABS.findIndex(([key]) => key === tab)
                const step = e.key === 'ArrowRight' ? 1 : e.key === 'ArrowLeft' ? -1 : 0
                if (step !== 0) {
                  e.preventDefault()
                  const next = TABS[(i + step + TABS.length) % TABS.length][0]
                  setTab(next)
                  document.getElementById('usage-tab-' + next)?.focus()
                }
              }}>
                {TABS.map(([key, label]) => (
                  <button
                    key={key}
                    id={'usage-tab-' + key}
                    type="button"
                    role="tab"
                    aria-selected={tab === key}
                    aria-controls="usage-tabpanel"
                    tabIndex={tab === key ? 0 : -1}
                    onClick={() => setTab(key)}
                  >{label}</button>
                ))}
              </div>
              <div role="tabpanel" id="usage-tabpanel" aria-labelledby={'usage-tab-' + tab}>
                <GroupTable groups={data.group === tab ? data.groups : []} by={tab} />
              </div>
            </section>

            <section className="panel">
              <h2>Most expensive tickets</h2>
              {data.top_tickets.length === 0 ? <p className="hint">No ticket runs in this period.</p> : (
                <ol className="top-tickets">
                  {data.top_tickets.map((t) => (
                    <li key={t.key}>
                      <Link to={`/projects/${t.project_id}/board#card-${encodeURIComponent(t.key)}`}><strong>{t.key}</strong></Link>
                      <span className="grow">{t.summary}</span>
                      <span className="num" title={tokenTotal(t, full)}>{tokenTotal(t)}</span>
                      <span className="hint">{t.runs} run{t.runs === 1 ? '' : 's'}</span>
                    </li>
                  ))}
                </ol>
              )}
            </section>
          </>
        )}
      </main>
    </Shell>
  )
}

/** How the runs' numbers were obtained: measured by trun, reported by the agent, or not at all. Merges use no agent. */
export function SourceBreakdown({ totals }: { totals: UsageReport['totals'] }) {
  const s = totals.by_source
  const missing = totals.unmeasured_runs
  const all = s.measured + s.self_reported + missing
  if (all === 0) {
    return <p className="hint">Only merge jobs in this period. They use no agent and no tokens.</p>
  }
  const pct = (n: number) => Math.round((n / all) * 100)
  // No inline styles (the CSP): the bar is SVG, one rect per source, with a small surface gap between them.
  const counts = [[s.measured, 'src-measured'], [s.self_reported, 'src-self'], [missing, 'src-none']] as const
  const present = counts.filter(([n]) => n > 0)
  let at = 0
  const parts = present.map(([n, className], i) => {
    const w = (n / all) * 100
    const part = { className, x: at, w, last: i === present.length - 1 }
    at += w
    return part
  })
  return (
    <section className="source-breakdown" aria-label="Where the numbers come from">
      <svg className="source-bar" viewBox="0 0 100 6" preserveAspectRatio="none" aria-hidden="true">
        {parts.map((p) => (
          <rect key={p.className} className={p.className} x={p.x} y={0} width={Math.max(0, p.w - (p.last ? 0 : 0.4))} height={6} />
        ))}
      </svg>
      <ul className="source-legend">
        <li><span className="swatch src-measured" aria-hidden="true" />Measured by trun: {s.measured} run{s.measured === 1 ? '' : 's'} ({pct(s.measured)}%)</li>
        <li><span className="swatch src-self" aria-hidden="true" />Self-reported: {s.self_reported} ({pct(s.self_reported)}%)</li>
        <li><span className="swatch src-none" aria-hidden="true" />Not measured: {missing} ({pct(missing)}%)</li>
      </ul>
    </section>
  )
}

export function GroupTable({ groups, by }: { groups: UsageGroup[]; by: UsageGroupBy }) {
  if (groups.length === 0) {
    return <p className="hint">Nothing to show.</p>
  }
  const head = { user: 'Person', project: 'Project', agent: 'Agent', model: 'Model', kind: 'Job kind', ticket: 'Ticket', day: 'Day' }[by]
  return (
    <div className="table-scroll">
      <table className="usage-table">
        <thead>
          <tr>
            <th scope="col">{head}</th>
            <th scope="col" className="num">Runs</th>
            <th scope="col" className="num">Input</th>
            <th scope="col" className="num">Output</th>
            <th scope="col" className="num">Cache read</th>
            <th scope="col" className="num">Cache write</th>
            <th scope="col" className="num">Total</th>
            <th scope="col" className="num">Est. cost</th>
          </tr>
        </thead>
        <tbody>
          {groups.map((g) => (
            <tr key={String(g.key)}>
              <th scope="row">
                {by === 'user' ? (
                  <span className="who-cell"><Avatar user={{ login: g.label, avatar_url: g.avatar_url ?? '' }} />{g.label}</span>
                ) : g.label}
              </th>
              <td className="num">{full(g.runs)}</td>
              {[g.input, g.output, g.cache_read, g.cache_write].map((n, i) => (
                <td key={i} className="num">{notMeasured(g) ? '—' : full(n)}</td>
              ))}
              <td className="num"><strong>{tokenTotal(g, full)}</strong></td>
              <td className="num">{money(g.cost_usd)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}

// --- the per-day chart: stacked bars, plain SVG ---------------------------------------------------------------------

const W = 720
const H = 240
const PAD = { top: 12, right: 12, bottom: 36, left: 56 }
const SERIES = [
  { key: 'input', label: 'Input', className: 'series-1' },
  { key: 'output', label: 'Output', className: 'series-2' },
  { key: 'cache', label: 'Cache (read + write)', className: 'series-3' },
] as const

function niceMax(n: number): number {
  if (n <= 0) {
    return 1
  }
  const pow = 10 ** Math.floor(Math.log10(n))
  const step = [1, 2, 2.5, 5, 10].find((s) => s * pow >= n) ?? 10
  return step * pow
}

/** A bar segment; the top one of a stack gets 4px rounded top corners. */
function segment(x: number, y: number, w: number, h: number, roundTop: boolean): string {
  const r = roundTop ? Math.min(4, w / 2, h) : 0
  return `M${x},${y + h}V${y + r}${r ? `Q${x},${y} ${x + r},${y}` : ''}H${x + w - r}${r ? `Q${x + w},${y} ${x + w},${y + r}` : ''}V${y + h}Z`
}

export function DayChart({ groups }: { groups: UsageGroup[] }) {
  const [showTable, setShowTable] = useState(false)
  const [hover, setHover] = useState<number | null>(null)
  const rows = groups.map((g) => ({ day: String(g.key), input: g.input, output: g.output, cache: g.cache_read + g.cache_write, total: g.total,
    unknown: notMeasured(g), text: tokenTotal(g, full) }))
  const max = niceMax(Math.max(0, ...rows.map((r) => r.total)))
  const plotW = W - PAD.left - PAD.right
  const plotH = H - PAD.top - PAD.bottom
  const slot = plotW / Math.max(1, rows.length)
  const barW = Math.max(1, slot - 2)
  const y = (v: number) => PAD.top + plotH - (v / max) * plotH
  const labelEvery = Math.ceil(rows.length / 8)
  const shown = hover !== null ? rows[hover] : null
  const add = (of: (g: UsageGroup) => number) => groups.reduce((a, g) => a + of(g), 0)
  const all = { total: add((g) => g.total), measured_runs: add((g) => g.measured_runs), unmeasured_runs: add((g) => g.unmeasured_runs) }
  const sum = tokenTotal(all, (n) => full(n) + ' tokens')

  return (
    <div className="day-chart">
      <ul className="chart-legend" aria-label="Series">
        {SERIES.map((s) => <li key={s.key}><span className={'swatch ' + s.className} aria-hidden="true" />{s.label}</li>)}
      </ul>
      <p className="chart-readout" aria-live="polite">
        {shown
          ? <>{shown.day}: <strong>{shown.text}</strong>{shown.unknown ? '' : ` tokens · input ${full(shown.input)} · output ${full(shown.output)} · cache ${full(shown.cache)}`}</>
          : <>{sum} over {rows.length} days. Point at a bar for its numbers.</>}
      </p>
      <svg viewBox={`0 0 ${W} ${H}`} className="chart" role="img" aria-labelledby="day-chart-title day-chart-desc"
        onMouseLeave={() => setHover(null)}>
        <title id="day-chart-title">Tokens per day, stacked by input, output and cache</title>
        <desc id="day-chart-desc">
          {rows.length} days from {rows[0]?.day ?? ''} to {rows[rows.length - 1]?.day ?? ''}; {sum} in all. The table view has every number.
        </desc>
        {[0, 0.5, 1].map((f) => (
          <g key={f}>
            <line className="grid" x1={PAD.left} x2={W - PAD.right} y1={y(max * f)} y2={y(max * f)} />
            <text className="axis" x={PAD.left - 6} y={y(max * f)} dy="0.32em" textAnchor="end">{compact(max * f)}</text>
          </g>
        ))}
        <text className="axis axis-title" transform={`translate(12 ${PAD.top + plotH / 2}) rotate(-90)`} textAnchor="middle">Tokens</text>
        <text className="axis axis-title" x={PAD.left + plotW / 2} y={H - 4} textAnchor="middle">Day (UTC)</text>
        {rows.map((r, i) => {
          const x = PAD.left + i * slot + (slot - barW) / 2
          const parts = [r.input, r.output, r.cache]
          const top = parts.reduce((last, v, k) => (v > 0 ? k : last), -1)
          let base = 0
          return (
            <g key={r.day} className={hover !== null && hover !== i ? 'dim' : undefined}>
              {parts.map((v, k) => {
                if (v <= 0) {
                  return null
                }
                const y0 = y(base + v)
                const h = y(base) - y0
                base += v
                // A 2px surface gap between stacked segments.
                const gap = k > 0 && h > 3 ? 2 : 0
                return <path key={k} className={SERIES[k].className} d={segment(x, y0, barW, Math.max(0.5, h - gap), k === top)} />
              })}
              {i % labelEvery === 0 && (
                <text className="axis" x={x + barW / 2} y={PAD.top + plotH + 14} textAnchor="middle">{r.day.slice(5)}</text>
              )}
              <rect className="hit" x={PAD.left + i * slot} y={PAD.top} width={slot} height={plotH}
                onMouseEnter={() => setHover(i)}>
                <title>{`${r.day}: ${r.text}${r.unknown ? '' : ` tokens (input ${full(r.input)}, output ${full(r.output)}, cache ${full(r.cache)})`}`}</title>
              </rect>
            </g>
          )
        })}
        <line className="baseline" x1={PAD.left} x2={W - PAD.right} y1={y(0)} y2={y(0)} />
      </svg>
      <button type="button" className="text" aria-expanded={showTable} aria-controls="day-table" onClick={() => setShowTable((v) => !v)}>
        {showTable ? 'Hide the table' : 'Show as a table'}
      </button>
      {showTable && (
        <div className="table-scroll" id="day-table">
          <table className="usage-table">
            <caption className="visually-hidden">Tokens per day</caption>
            <thead>
              <tr>
                <th scope="col">Day (UTC)</th>
                <th scope="col" className="num">Input</th>
                <th scope="col" className="num">Output</th>
                <th scope="col" className="num">Cache</th>
                <th scope="col" className="num">Total</th>
              </tr>
            </thead>
            <tbody>
              {rows.map((r) => (
                <tr key={r.day}>
                  <th scope="row">{r.day}</th>
                  {[r.input, r.output, r.cache].map((n, i) => (
                    <td key={i} className="num">{r.unknown ? '—' : full(n)}</td>
                  ))}
                  <td className="num">{r.text}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  )
}
