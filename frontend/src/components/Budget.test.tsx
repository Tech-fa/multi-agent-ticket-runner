import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { renderToStaticMarkup } from 'react-dom/server'
import { MemoryRouter } from 'react-router-dom'
import { describe, expect, it } from 'vitest'
import { FlashProvider } from '../flash'
import type { TokenBudget } from '../types'
import { BudgetCard } from './Budget'

/** The budget settings as HTML, with this limit saved. */
function budgetHtml(maxTokens: number | null): string {
  const budget: TokenBudget = {
    max_tokens: maxTokens, period: 'week', timezone: 'UTC', window_start: '2026-12-07T00:00:00+00:00',
    resets_at: '2026-12-14T00:00:00+00:00', resets_at_local: '2026-12-14T00:00:00+00:00', used: 0, remaining: maxTokens,
    exceeded: false, runs: 0, breakdown: { input: 0, output: 0, cache_read: 0, cache_write: 0 }, summary: '',
  }
  const client = new QueryClient()
  client.setQueryData(['budget', 1], budget)
  return renderToStaticMarkup(
    <QueryClientProvider client={client}>
      <MemoryRouter><FlashProvider><BudgetCard projectId={1} /></FlashProvider></MemoryRouter>
    </QueryClientProvider>,
  )
}

function amountField(html: string): string | undefined {
  const input = /<input[^>]*id="budget-amount"[^>]*>/.exec(html)?.[0] ?? ''
  return /value="([^"]*)"/.exec(input)?.[1]
}

describe('BudgetCard', () => {
  it.each([
    [999, '999'],
    [500_000, '500k'],
    [2_000_000, '2M'],
    [10_500, '10,500'],
    [999_999, '999,999'],
    [1_234_567, '1,234,567'],
  ])('fills the field for a limit of %i with %s', (limit, shown) => {
    expect(amountField(budgetHtml(limit))).toBe(shown)
  })

  // The hint under the field states the number that Save sends.
  it('reads a limit that is not round back as the same number', () => {
    expect(budgetHtml(1_234_567)).toContain('1,234,567 tokens per week.')
  })

  it('leaves the field empty when no limit is set', () => {
    expect(amountField(budgetHtml(null))).toBe('')
  })
})
