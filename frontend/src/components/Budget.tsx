// The token budget for one project: the most tokens you want your own agents to spend there per day, week or month.
// Soft: trun takes no new job once it is reached (merges still run, they use no tokens), and a job already running finishes.

import { useState, type FormEvent } from 'react'
import { useQuery } from '@tanstack/react-query'
import { api, messageOf } from '../api'
import type { BudgetPeriod, TokenBudget } from '../types'
import { useRun } from '../useRun'

const PERIOD_WORDS: Record<BudgetPeriod, string> = { day: 'today', week: 'this week', month: 'this month' }

/** 2100000 -> "2.1M", 500000 -> "500k" */
function compactTokens(n: number): string {
  const one = (v: number) => v.toFixed(1).replace(/\.0$/, '')
  if (n >= 1_000_000_000) {
    return one(n / 1_000_000_000) + 'B'
  }
  if (n >= 1_000_000) {
    return one(n / 1_000_000) + 'M'
  }
  return n >= 1000 ? (n >= 10_000 ? Math.round(n / 1000) : one(n / 1000)) + 'k' : String(n)
}

/** "500k", "2M", "1.5m", "2,000,000" or "2000000" -> a whole number of tokens; null when it is not one. */
function parseTokens(text: string): number | null {
  const m = /^(\d+(?:\.\d+)?)\s*([kmb])?$/i.exec(text.trim().replace(/[,_\s](?=\d)/g, ''))
  if (!m) {
    return null
  }
  const scale = { k: 1e3, m: 1e6, b: 1e9 }[(m[2] ?? '').toLowerCase() as 'k' | 'm' | 'b'] ?? 1
  const n = Math.round(Number(m[1]) * scale)
  return Number.isSafeInteger(n) && n >= 1 && n <= 1e12 ? n : null
}

/** When the budget resets, in its own timezone: "Mon 21 Dec, 00:00 Europe/Berlin". */
function resetText(b: TokenBudget): string {
  try {
    const when = new Date(b.resets_at).toLocaleString('en-GB', {
      timeZone: b.timezone, weekday: 'short', day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit',
    })
    return when + ' ' + b.timezone
  } catch {
    return b.resets_at
  }
}

function browserZone(): string {
  try {
    return Intl.DateTimeFormat().resolvedOptions().timeZone || 'UTC'
  } catch {
    return 'UTC'
  }
}

function zones(current: string): string[] {
  let all: string[] = []
  try {
    all = Intl.supportedValuesOf('timeZone')
  } catch {
    all = []
  }
  return Array.from(new Set(['UTC', current, browserZone(), ...all])).sort((a, b) => (a === 'UTC' ? -1 : b === 'UTC' ? 1 : a.localeCompare(b)))
}

function useBudget(projectId: number) {
  return useQuery({
    queryKey: ['budget', projectId],
    queryFn: () => api.get<TokenBudget>(`/api/projects/${projectId}/budget`),
    enabled: projectId > 0,
  })
}

/** used / max as an SVG bar (no inline styles: the CSP). Full and red once the budget is reached. */
function BudgetBar({ budget }: { budget: TokenBudget }) {
  const max = budget.max_tokens ?? 0
  const share = max > 0 ? Math.min(1, budget.used / max) : 0
  const label = max > 0 ? `${compactTokens(budget.used)} of ${compactTokens(max)} tokens used (${Math.round((budget.used / max) * 100)}%)` : ''
  return (
    <svg className="budget-bar" viewBox="0 0 100 6" preserveAspectRatio="none" role="img" aria-label={label}>
      <rect className="budget-track" x={0} y={0} width={100} height={6} />
      <rect className={budget.exceeded ? 'budget-used over' : 'budget-used'} x={0} y={0} width={share * 100} height={6} />
    </svg>
  )
}

/** One line for the top of the Usage page when a project is selected. */
export function BudgetLine({ projectId }: { projectId: number }) {
  const budget = useBudget(projectId)
  const b = budget.data
  if (projectId <= 0 || !b) {
    return null
  }
  if (b.max_tokens === null) {
    return (
      <p className="hint budget-line">
        Your agents used <strong>{compactTokens(b.used)}</strong> tokens {PERIOD_WORDS[b.period]} in this project.
        No token budget is set (Project settings).
      </p>
    )
  }
  return (
    <div className={b.exceeded ? 'budget-line reached' : 'budget-line'}>
      <p>
        {b.exceeded ? 'Token budget reached for this project: ' : 'Your token budget for this project: '}
        <strong>{compactTokens(b.used)}</strong> of {compactTokens(b.max_tokens)} {PERIOD_WORDS[b.period]}
        {b.exceeded ? '; trun takes no new jobs here until ' : '; resets '}{resetText(b)}.
      </p>
      <BudgetBar budget={b} />
    </div>
  )
}

/** Project settings: set, change or remove your budget for this project, and see this period's use. */
export function BudgetCard({ projectId }: { projectId: number }) {
  const budget = useBudget(projectId)
  return (
    <section className="panel" aria-labelledby="budget-title">
      <h2 id="budget-title">Token budget</h2>
      <p className="hint">
        The most tokens you want your own agents to use on <em>this project</em>. It is soft: once it is reached,{' '}
        <code>trun work</code> takes no new implement, review or draft job for this project until the period resets (merges
        still run; they use no tokens), and a job already running finishes. Other projects use their own limits.
      </p>
      {budget.isError && <p className="error" role="alert">{messageOf(budget.error)}</p>}
      {budget.data && (
        <BudgetForm
          key={JSON.stringify([budget.data.max_tokens, budget.data.period, budget.data.timezone])}
          projectId={projectId}
          budget={budget.data}
        />
      )}
    </section>
  )
}

function BudgetForm({ projectId, budget }: { projectId: number; budget: TokenBudget }) {
  const { run, busy } = useRun()
  const [amount, setAmount] = useState(budget.max_tokens === null ? '' : compactTokens(budget.max_tokens))
  const [period, setPeriod] = useState<BudgetPeriod>(budget.period)
  const [zone, setZone] = useState(budget.max_tokens === null && budget.timezone === 'UTC' ? browserZone() : budget.timezone)
  const parsed = parseTokens(amount)
  const invalid = amount.trim() !== '' && parsed === null
  const b = budget.breakdown
  const base = `/api/projects/${projectId}/budget`

  async function save(event: FormEvent) {
    event.preventDefault()
    if (parsed === null) {
      return
    }
    await run(() => api.put<TokenBudget>(base, { max_tokens: parsed, period, timezone: zone }))
  }

  return (
    <>
      {budget.max_tokens !== null && (
        <div className="budget-status">
          <p>
            <strong>{compactTokens(budget.used)}</strong> of {compactTokens(budget.max_tokens)} tokens {PERIOD_WORDS[budget.period]}
            {budget.exceeded ? ': reached. trun takes no new jobs until the reset.' : ` (${compactTokens(budget.remaining ?? 0)} left).`}
          </p>
          <BudgetBar budget={budget} />
          <p className="hint">Resets {resetText(budget)}.</p>
        </div>
      )}
      {budget.max_tokens === null && (
        <p className="hint">No limit. Your agents used {compactTokens(budget.used)} tokens {PERIOD_WORDS[budget.period]} on this project.</p>
      )}
      <dl className="budget-breakdown">
        <div><dt>Input</dt><dd>{b.input.toLocaleString('en-US')}</dd></div>
        <div><dt>Output</dt><dd>{b.output.toLocaleString('en-US')}</dd></div>
        <div><dt>Cache read</dt><dd>{b.cache_read.toLocaleString('en-US')}</dd></div>
        <div><dt>Cache write</dt><dd>{b.cache_write.toLocaleString('en-US')}</dd></div>
      </dl>
      <p className="hint">Cache reads are usually most of Claude Code&apos;s tokens: each turn re-reads the conversation from the cache.</p>
      <form className="budget-form" onSubmit={(e) => void save(e)}>
        <label htmlFor="budget-amount">Max tokens
          <input id="budget-amount" inputMode="decimal" placeholder="e.g. 500k or 2M" value={amount} aria-invalid={invalid}
                 aria-describedby="budget-amount-hint" onChange={(e) => setAmount(e.target.value)} />
        </label>
        <label htmlFor="budget-period">Per
          <select id="budget-period" value={period} onChange={(e) => setPeriod(e.target.value as BudgetPeriod)}>
            <option value="day">Day</option>
            <option value="week">Week (from Monday)</option>
            <option value="month">Month</option>
          </select>
        </label>
        <label htmlFor="budget-zone">Timezone
          <select id="budget-zone" value={zone} onChange={(e) => setZone(e.target.value)}>
            {zones(zone).map((z) => <option key={z} value={z}>{z}</option>)}
          </select>
        </label>
        <div className="budget-actions">
          <button type="submit" disabled={busy || parsed === null}>Save</button>
          {budget.max_tokens !== null && (
            <button type="button" className="secondary" disabled={busy}
                    onClick={() => void run(() => api.put<TokenBudget>(base, { max_tokens: null, period, timezone: zone }))}>
              Remove limit
            </button>
          )}
        </div>
      </form>
      <p id="budget-amount-hint" className={invalid ? 'error' : 'hint'}>
        {invalid ? 'Write a number of tokens, like 500k, 2M or 2000000.' : parsed !== null ? `${parsed.toLocaleString('en-US')} tokens per ${period}.` : 'Plain digits, or k / M / B.'}
      </p>
    </>
  )
}