import { renderToStaticMarkup } from 'react-dom/server'
import { MemoryRouter } from 'react-router-dom'
import { describe, expect, it } from 'vitest'
import type { AgentContribution, ContributionNumbers, Contributions } from '../types'
import { ContributionsView } from './Contributions'

const numbers = (over: Partial<ContributionNumbers> = {}): ContributionNumbers => ({
  tickets_done: 0, tickets_reviewed: 0, runs: 1, measured_runs: 1, unmeasured_runs: 0, input: 0, output: 0, cache_read: 0, cache_write: 0, total: 0, cost_usd: null, ...over,
})

const agent = (login: string, name: string, over: Partial<ContributionNumbers>): AgentContribution => ({
  user: { id: login.length, login, avatar_url: '' }, agent: name, last_run_at: '2026-12-10T10:00:00+00:00', ...numbers(over),
})

/** The page's text without tags, cells separated by "|". */
function text(data: Contributions): string {
  return renderToStaticMarkup(<MemoryRouter><ContributionsView data={data} /></MemoryRouter>)
    .replace(/<\/(?:td|th|p)>/g, '|').replace(/<[^>]+>/g, '').replace(/&lt;/g, '<')
}

describe('ContributionsView', () => {
  it('shows tickets, tokens and the share of the project for each agent', () => {
    const shown = text({
      scope: 'owner',
      agents: [agent('alice', 'claude', { tickets_done: 3, tickets_reviewed: 2, runs: 7, total: 1_500_000 }), agent('bob', '', { total: 1000 })],
      totals: numbers({ tickets_done: 3, tickets_reviewed: 2, runs: 8, total: 2_000_000 }),
    })
    expect(shown).toContain('alice · claude|3|2|7|1.5M|75%|2026-12-10')
    expect(shown).toContain('bob · unknown agent|0|0|1|1k|<1%|')
    expect(shown).not.toContain('only your own agents')
    expect(shown.toLowerCase()).not.toContain('not measured')
  })

  it('shows "Not measured" for an agent without usage, and no share', () => {
    const shown = text({
      scope: 'owner',
      agents: [agent('alice', 'claude', { runs: 3, measured_runs: 0, unmeasured_runs: 3 })],
      totals: numbers({ runs: 4, total: 500, unmeasured_runs: 3 }),
    })
    expect(shown).toContain('alice · claude|0|0|3|Not measured|—|')
  })

  it('shows the known total and the number of unmeasured jobs when an agent has both', () => {
    const shown = text({
      scope: 'owner',
      agents: [agent('alice', 'claude', { runs: 3, total: 1500, measured_runs: 1, unmeasured_runs: 2 })],
      totals: numbers({ runs: 4, total: 3000, measured_runs: 2, unmeasured_runs: 2 }),
    })
    expect(shown).toContain('alice · claude|0|0|3|1.5k (2 not measured)|50%|')
    expect(shown).toContain('2 jobs were not measured. Tokens that were not measured are missing from the total, so the shares are not exact.')
  })

  it('shows 0 for an agent that only merged', () => {
    const shown = text({
      scope: 'owner',
      agents: [agent('alice', '', { measured_runs: 0 })],
      totals: numbers({ runs: 2, total: 500 }),
    })
    expect(shown).toContain('alice · unknown agent|0|0|1|0|0%|')
  })

  it('tells a member that the table holds only their own agents', () => {
    const shown = text({ scope: 'member', agents: [], totals: numbers({ total: 10 }) })
    expect(shown).toContain('only your own agents')
    expect(shown).toContain('Your agents have not worked on this project yet.')
  })

  it('says so when no agent has worked on the project', () => {
    expect(text({ scope: 'owner', agents: [], totals: numbers({ runs: 0 }) })).toContain('No agent has worked on this project yet.')
  })
})
