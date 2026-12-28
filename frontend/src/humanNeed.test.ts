/** @vitest-environment jsdom */

import { act, createElement } from 'react'
import { createRoot } from 'react-dom/client'
import { describe, expect, it } from 'vitest'
import { HumanNeedSummary } from './components/HumanNeed'
import type { HumanNeed } from './types'

function render(need: HumanNeed, showWho = true): HTMLElement {
  const host = document.createElement('div')
  document.body.appendChild(host)
  const root = createRoot(host)
  act(() => {
    root.render(createElement(HumanNeedSummary, { need, showWho }))
  })
  return host
}

const approve: HumanNeed = {
  kind: 'approve_work',
  label: 'Approve the work',
  action: 'Press "Approve" or "Ask for changes".',
  next: "Approve: CI and agent review follow. Ask for changes: back to to-do with the person's text.",
  progress: 'Work finished, not reviewed yet',
  pr_url: null,
  move_to_todo: false,
  can_act: false,
  who_can_act: 'a project owner',
}

describe('Needs human card copy', () => {
  it('shows the label, the action, what happens next, and how far the ticket is', () => {
    const host = render(approve)
    const text = host.textContent ?? ''
    expect(text).toContain('Approve the work')
    expect(text).toContain('Work finished, not reviewed yet')
    expect(text).toContain('Ask for changes')
    expect(text).toContain('CI and agent review')
    expect(text).toContain('Waiting for a project owner to act.')
    expect(text).not.toContain('Move to to-do')
  })

  it('links Approve on GitHub to the pull request', () => {
    const host = render({
      kind: 'approve_github',
      label: 'Approve on GitHub',
      action: 'Open the pull request on GitHub and approve it, or request changes there.',
      next: 'Approved: it is merged without further action on the board. Changes requested: back to to-do.',
      progress: 'Reviewed, ready to merge',
      pr_url: 'https://github.com/acme/shop/pull/9',
      move_to_todo: false,
      can_act: true,
    })
    const link = host.querySelector('a')
    expect(link?.getAttribute('href')).toBe('https://github.com/acme/shop/pull/9')
    expect(host.textContent).toContain('Reviewed, ready to merge')
    expect(host.textContent).not.toContain('Move to to-do')
  })
})
