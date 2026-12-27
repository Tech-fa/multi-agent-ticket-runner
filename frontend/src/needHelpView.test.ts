/** @vitest-environment jsdom */

import { act, createElement } from 'react'
import { createRoot } from 'react-dom/client'
import { describe, expect, it } from 'vitest'
import { NeedHelp } from './components/NeedHelp'

function render(steps: string, note: string): HTMLElement {
  const host = document.createElement('div')
  document.body.appendChild(host)
  const root = createRoot(host)
  act(() => {
    root.render(createElement(NeedHelp, { steps, note }))
  })
  return host
}

describe('NeedHelp view', () => {
  it('shows the latest steps above a folded attempt history', () => {
    const host = render(
      'The job token cannot change workflow files.\n\n1. Push it:\n```\ngit push\n```',
      'Implementation stuck, attempt 1 of 3 (alice): long report',
    )
    const text = host.textContent ?? ''
    expect(text.indexOf('What you need to do')).toBeGreaterThanOrEqual(0)
    expect(text.indexOf('What you need to do')).toBeLessThan(text.indexOf('Attempt history'))
    const history = host.querySelector('details.need-help-history') as HTMLDetailsElement | null
    expect(history).not.toBeNull()
    expect(history?.open).toBe(false)
    expect(host.querySelector('button[aria-label^="Copy:"]')).not.toBeNull()
    expect(host.innerHTML).not.toContain('<script')
  })

  it('shows an old note as today when there are no steps', () => {
    const host = render('', 'Which DB?')
    expect(host.textContent).toContain('Needs human')
    expect(host.textContent).toContain('Which DB?')
    expect(host.textContent).not.toContain('Why it is blocked')
  })
})
