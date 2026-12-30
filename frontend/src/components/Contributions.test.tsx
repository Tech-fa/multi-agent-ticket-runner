import { renderToStaticMarkup } from 'react-dom/server'
import { MemoryRouter } from 'react-router-dom'
import { describe, expect, it } from 'vitest'
import type { AgentContribution, ContributionNumbers, Contributions } from '../types'
import { ContributionsView } from './Contributions'

const numbers = (over: Partial<ContributionNumbers> = {}): ContributionNumbers => ({
  tickets_done: 0, tickets_reviewed: 0, runs: 1, input: 0, output: 0, cache_read: 0, cache_write: 0, total: 0, cost_usd: null, ...over,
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
