import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import type { ReactNode } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import { describe, expect, it } from 'vitest'
import { FlashProvider } from '../flash'
import { LogPage } from './Log'
import type { TicketRun, UsageCoverage, UsageGroup, UsageTotals } from '../types'
import { TicketView } from './TicketView'
import { DayChart, GroupTable, SourceBreakdown } from './Usage'

/** The page's text without tags, with these API answers already loaded. */
function text(page: ReactNode, path: string, answers: [string[], unknown][]): string {
  const client = new QueryClient()
  for (const [key, answer] of answers) {
    client.setQueryData(key, answer)
  }
  return renderToStaticMarkup(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={[path]}><FlashProvider>{page}</FlashProvider></MemoryRouter>
    </QueryClientProvider>,
  ).replace(/<[^>]+>/g, '')
}

function logText(totalTokens: number): string {
  const run = {
    run_id: 'r1', kind: 'implement', login: 'alice', machine: 'laptop', agent: 'claude', model: '', outcome: 'done', note: '',
    started_at: '2026-12-10T10:00:00+00:00', ended_at: '2026-12-10T11:00:00+00:00', last_heartbeat: '', total_tokens: totalTokens,
  }
  const ticket = { key: 'RUN-1', summary: 'A ticket', status: 'done', project_id: 1, help_note: '' }
  return text(<Routes><Route path="/tickets/:key/log" element={<LogPage />} /></Routes>, '/tickets/RUN-1/log', [
    [['ticket-log', 'RUN-1'], { ticket, runs: [run], entries: [] }],
  ])
}

function ticketText(tokens: { card: number; runs: number; run: number }, over: {
  kind?: TicketRun['kind']; source?: TicketRun['usage']['source']; coverage?: UsageCoverage
} = {}): string {
  const usage = { input_tokens: 0, output_tokens: 0, cache_read_tokens: 0, cache_write_tokens: 0, cost_usd: null }
  const card = {
    key: 'RUN-1', status: 'done', summary: 'A ticket', description: '', epic: '', phase: null, priority: '', estimate_days: null,
    updated_at: '2026-12-10T11:00:00+00:00', created_at: '', help_note: '', evidence: '', bug_of: '', test_instructions: '',
    prs: [], pr_urls: [], pr_comments: [], depends_on: [], blockers: [], criteria: [], requirements: [], files: [], test_needs: [],
    spec: null, usage_total: { ...usage, total_tokens: tokens.card, runs: 1 },
  }
  const run = {
    run_id: 'r1', kind: over.kind ?? 'implement', user: { id: 1, login: 'alice', avatar_url: '' }, machine: 'laptop', agent: 'claude', model: '',
    started_at: '2026-12-10T10:00:00+00:00', ended_at: '2026-12-10T11:00:00+00:00', duration_seconds: 3600, outcome: 'done',
    usage: { ...usage, total_tokens: tokens.run, model: '', source: over.source ?? 'measured' },
  }
  const view = (
    <TicketView ticketKey="RUN-1" projectId={1} statusByKey={{}} glossary={{}} canEdit={false} canPropose={false}
                onClose={() => {}} onEdit={() => {}} onStop={() => {}} onReportBug={() => {}} />
  )
  return text(view, '/', [
    [['ticket', 'RUN-1'], { ticket: card }],
    [['runs', 'RUN-1'], { key: 'RUN-1', runs: [run], totals: { total: tokens.runs, ...(over.coverage ?? { measured_runs: 1, unmeasured_runs: 0 }) } }],
    [['history', 'RUN-1'], { events: [] }],
  ])
}

describe('token counts', () => {
  it.each([[1500, '1.5k'], [2_000_000, '2M'], [3_200_000_000, '3.2B']])('writes %i as %s on the log page', (n, shown) => {
    expect(logText(n)).toContain(` · ${shown} tokens`)
  })

  it('writes the ticket total, the total of its runs and each run the same way on the ticket', () => {
    const shown = ticketText({ card: 3_200_000_000, runs: 2_500_000_000, run: 1500 })
    expect(shown).toContain(' · 3.2B tokens')
    expect(shown).toContain('Runs (1, 2.5B tokens)')
    expect(shown).toContain(' · 1.5k tokens')
  })
})

describe('tokens that were not measured', () => {
  const nothing = { card: 0, runs: 0, run: 0 }
  const numbers = { runs: 3, input: 0, output: 0, cache_read: 0, cache_write: 0, total: 0, cost_usd: null }

  it('says so on a job run of the ticket and for all its runs', () => {
    const shown = ticketText(nothing, { source: 'unavailable', coverage: { measured_runs: 0, unmeasured_runs: 1 } })
    expect(shown).toContain('Runs (1, not measured)')
    expect(shown).toContain(' · Not measured')
    expect(shown).not.toContain('0 tokens')
  })

  it('adds the number of unmeasured runs to the known total of the ticket', () => {
    const shown = ticketText({ ...nothing, runs: 1500 }, { coverage: { measured_runs: 1, unmeasured_runs: 2 } })
    expect(shown).toContain('Runs (1, 1.5k tokens (2 not measured))')
  })

  it('shows 0 tokens for a merge, which uses no agent', () => {
    const shown = ticketText(nothing, { kind: 'merge', source: 'unavailable', coverage: { measured_runs: 0, unmeasured_runs: 0 } })
    expect(shown).toContain(' · 0 tokens')
    expect(shown.toLowerCase()).not.toContain('not measured')
  })

  it('says so in the breakdown of the Usage page', () => {
    const group = (label: string, over: Partial<UsageGroup>): UsageGroup =>
      ({ key: label, label, measured_runs: 0, unmeasured_runs: 0, ...numbers, ...over })
    const shown = text(<GroupTable by="agent" groups={[
      group('codex', { unmeasured_runs: 3 }),
      group('claude', { measured_runs: 1, unmeasured_runs: 2, input: 1500, total: 1500 }),
    ]} />, '/', [])
    expect(shown).toContain('codex3————Not measured—')
    expect(shown).toContain('claude31,5000001,500 (2 not measured)—')
  })

  it('says so in the chart per day', () => {
    const day = (key: string, over: Partial<UsageGroup>): UsageGroup =>
      ({ key, label: key, measured_runs: 0, unmeasured_runs: 0, ...numbers, ...over })
    const shown = text(<DayChart groups={[day('2026-12-10', { unmeasured_runs: 3 }), day('2026-12-11', { unmeasured_runs: 1 })]} />, '/', [])
    expect(shown).toContain('Not measured over 2 days.')
    expect(shown).toContain('2026-12-10: Not measured')
    expect(shown).not.toContain('0 tokens')
  })

  it('leaves merges out of the runs that were not measured', () => {
    const totals: UsageTotals = {
      ...numbers, runs: 4, measured_runs: 1, unmeasured_runs: 1, cost_known_runs: 0,
      by_source: { measured: 1, self_reported: 0, unavailable: 3 },
    }
    expect(text(<SourceBreakdown totals={totals} />, '/', [])).toContain('Not measured: 1 (50%)')
  })
})
