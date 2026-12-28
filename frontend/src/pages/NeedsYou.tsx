// Tickets and owner chores that wait for this person. Hidden when the list is empty.

import { Link } from 'react-router-dom'
import { githubPrHref, githubPrNumber } from '../githubPrHref'
import type { Board, JoinRequest, NeedsYouItem } from '../types'

interface NeedRow {
  key: string
  text: string
  to?: string
  answerKey?: string
  cardKey?: string
  hrefs?: string[]
}

function githubRows(items: NeedsYouItem[]): NeedRow[] {
  const byKey = new Map<string, string[]>()
  for (const item of items) {
    if (item.kind !== 'github_approve') {
      continue
    }
    const href = githubPrHref(item.pr_url ?? '')
    if (href === null) {
      continue
    }
    const list = byKey.get(item.key) ?? []
    if (!list.includes(href)) {
      list.push(href)
    }
    byKey.set(item.key, list)
  }
  const rows: NeedRow[] = []
  for (const [key, hrefs] of byKey) {
    rows.push({ key: 'github-' + key, text: 'Approve ' + key + ' on GitHub', hrefs })
  }
  return rows
}

export function NeedsYou({ projectId, items, canEdit, pendingProposals, joinRequests }: {
  projectId: number
  items: Board['needs_you']
  canEdit: boolean
  pendingProposals: number
  joinRequests: JoinRequest[]
}) {
  const rows: NeedRow[] = []
  for (const item of items) {
    if (item.kind === 'answer') {
      rows.push({ key: 'blocked-' + item.key, text: item.key + ' needs an answer', answerKey: item.key })
    }
  }
  rows.push(...githubRows(items))
  if (canEdit) {
    for (const item of items) {
      if (item.kind === 'approve') {
        rows.push({ key: 'approve-' + item.key, text: 'Approve ' + item.key + ' for review', cardKey: item.key })
      }
    }
    if (pendingProposals > 0) {
      rows.push({
        key: 'proposals',
        text: pendingProposals === 1 ? 'One proposal waits for an owner' : pendingProposals + ' proposals wait for an owner',
        to: `/projects/${projectId}/proposals`,
      })
    }
    if (joinRequests.length > 0) {
      rows.push({
        key: 'joins',
        text: joinRequests.length === 1
          ? joinRequests[0].user.login + ' asked to join'
          : joinRequests.length + ' people asked to join',
        to: `/projects/${projectId}/settings/members`,
      })
    }
  }
  if (rows.length === 0) {
    return null
  }
  return (
    <section className="needs-you" aria-label="Needs you">
      <h2>Needs you</h2>
      <ul>
        {rows.map((row) => (
          <li key={row.key}>
            {row.hrefs && row.hrefs.length > 1
              ? <>
                  {row.text}
                  {' '}
                  {row.hrefs.map((href, i) => (
                    <a key={href} href={href} target="_blank" rel="noopener noreferrer">
                      {i > 0 ? ', ' : ''}pull request {githubPrNumber(href)}
                    </a>
                  ))}
                </>
              : row.hrefs && row.hrefs.length === 1
                ? <a href={row.hrefs[0]} target="_blank" rel="noopener noreferrer">{row.text}</a>
                : row.to
                  ? <Link to={row.to}>{row.text}</Link>
                  : row.answerKey
                    ? <a href={'#answer-' + encodeURIComponent(row.answerKey)}>{row.text}</a>
                    : <a href={'#card-' + encodeURIComponent(row.cardKey ?? '')}>{row.text}</a>}
          </li>
        ))}
      </ul>
    </section>
  )
}
