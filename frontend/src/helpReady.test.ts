/** @vitest-environment jsdom */

import { act, createElement } from 'react'
import { createRoot } from 'react-dom/client'
import { describe, expect, it } from 'vitest'
import { HelpReady } from './components/HelpReady'

function render(summary: string, at: string): HTMLElement {
  const host = document.createElement('div')
  document.body.appendChild(host)
  const root = createRoot(host)
  act(() => {
    root.render(createElement(HelpReady, { ready: { summary, at } }))
  })
  return host
}

describe('HelpReady view', () => {
  it('shows that the ticket may be ready, with the change as plain text', () => {
    const host = render('New commit abc1234', '2026-12-16T10:05:00+00:00')
    const text = host.textContent ?? ''
    expect(text).toContain('This may be ready to continue')
    expect(text).toContain('New commit abc1234')
    expect(host.innerHTML).not.toContain('<script')
    expect(host.querySelector('time')?.getAttribute('dateTime')).toBe('2026-12-16T10:05:00+00:00')
  })
})
