/** @vitest-environment jsdom */

import { act, createElement } from 'react'
import { createRoot } from 'react-dom/client'
import { MemoryRouter } from 'react-router-dom'
import { describe, expect, it } from 'vitest'
import { githubPrHref } from './githubPrHref'
import { NeedsYou } from './pages/NeedsYou'
import type { JoinRequest, NeedsYouItem } from './types'

const joinAsk: JoinRequest = {
  id: 1,
  project_id: 1,
  project_name: 'Shop',
  role: 'member',
  status: 'pending',
  note: '',
  decision_note: '',
  requested_at: '2026-12-28T00:00:00+00:00',
  decided_at: '',
  user: { id: 9, login: 'sam', name: 'Sam', avatar_url: '' },
  github_repo: 'acme/shop',
  github_access: 'write',
}

function render(items: NeedsYouItem[], canEdit = true, joinRequests: JoinRequest[] = []): HTMLElement {
  const host = document.createElement('div')
  document.body.appendChild(host)
  const root = createRoot(host)
  act(() => {
    root.render(createElement(MemoryRouter, null, createElement(NeedsYou, {
      projectId: 1,
      items,
      canEdit,
      pendingProposals: canEdit ? 1 : 0,
      joinRequests,
    })))
  })
  return host
}

describe('githubPrHref', () => {
  it('keeps a stored github.com pull request and refuses every other address', () => {
    expect(githubPrHref('https://github.com/acme/shop/pull/70')).toBe('https://github.com/acme/shop/pull/70')
    expect(githubPrHref('https://github.com/acme/shop/pull/70/')).toBe('https://github.com/acme/shop/pull/70')
    expect(githubPrHref('http://github.com/acme/shop/pull/70')).toBeNull()
    expect(githubPrHref('https://github.com.evil.example/acme/shop/pull/70')).toBeNull()
    expect(githubPrHref('https://evil.example/https://github.com/acme/shop/pull/70')).toBeNull()
    expect(githubPrHref('https://bitbucket.org/acme/shop/pull/70')).toBeNull()
    expect(githubPrHref('javascript:alert(1)')).toBeNull()
  })
})

describe('Needs you GitHub approval', () => {
  it('shows Approve KEY on GitHub and opens each waiting pull request in a new tab', () => {
    const host = render([
      { kind: 'github_approve', key: 'RUN-113', pr_url: 'https://github.com/Tech-fa/multi-agent-ticket-runner/pull/70' },
      { kind: 'github_approve', key: 'RUN-113', pr_url: 'https://github.com/Tech-fa/multi-agent-ticket-runner/pull/71' },
    ])
    expect(host.textContent).toContain('Approve RUN-113 on GitHub')
    const links = [...host.querySelectorAll('a')].filter((a) => (a.getAttribute('href') ?? '').includes('/pull/'))
    expect(links.map((a) => a.getAttribute('href'))).toEqual([
      'https://github.com/Tech-fa/multi-agent-ticket-runner/pull/70',
      'https://github.com/Tech-fa/multi-agent-ticket-runner/pull/71',
    ])
    for (const link of links) {
      expect(link.getAttribute('target')).toBe('_blank')
      expect(link.getAttribute('rel') ?? '').toContain('noopener')
    }
  })

  it('does not open a link that is not a github.com pull request', () => {
    const host = render([
      { kind: 'github_approve', key: 'RUN-113', pr_url: 'https://evil.example/pull/70' },
    ])
    expect(host.querySelector('a[href*="evil"]')).toBeNull()
    expect(host.textContent ?? '').not.toContain('Approve RUN-113 on GitHub')
  })

  it('drops the GitHub row when the board no longer lists it, and keeps the other rows', () => {
    const waiting = render([
      { kind: 'answer', key: 'RUN-1' },
      { kind: 'approve', key: 'RUN-2' },
      { kind: 'github_approve', key: 'RUN-113', pr_url: 'https://github.com/acme/shop/pull/70' },
    ], true, [joinAsk])
    expect(waiting.textContent).toContain('RUN-1 needs an answer')
    expect(waiting.textContent).toContain('Approve RUN-2 for review')
    expect(waiting.textContent).toContain('One proposal waits for an owner')
    expect(waiting.textContent).toContain('sam asked to join')
    expect(waiting.textContent).toContain('Approve RUN-113 on GitHub')

    const cleared = render([
      { kind: 'answer', key: 'RUN-1' },
      { kind: 'approve', key: 'RUN-2' },
    ], true, [joinAsk])
    expect(cleared.textContent).toContain('RUN-1 needs an answer')
    expect(cleared.textContent).toContain('Approve RUN-2 for review')
    expect(cleared.textContent).toContain('sam asked to join')
    expect(cleared.textContent).not.toContain('Approve RUN-113 on GitHub')
  })
})
