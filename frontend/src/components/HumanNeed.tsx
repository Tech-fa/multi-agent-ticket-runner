import { useState, type FormEvent } from 'react'
import { api, seg } from '../api'
import type { Card, HumanNeed as HumanNeedInfo } from '../types'
import { useRun } from '../useRun'

export function HumanNeedSummary({ need, showWho }: { need: HumanNeedInfo; showWho?: boolean }) {
  return (
    <div className="human-need">
      <p className="human-need-label">{need.label}</p>
      {need.progress !== '' && <p className="human-need-progress">{need.progress}</p>}
      <p className="human-need-action">What you need to do: {need.action}</p>
      {need.pr_url && (
        <p className="human-need-pr">
          <a href={need.pr_url} target="_blank" rel="noopener noreferrer">Open the pull request</a>
        </p>
      )}
      <p className="human-need-next">What happens next: {need.next}</p>
      {showWho && need.can_act === false && (need.who_can_act ?? '') !== '' && (
        <p className="hint">Waiting for {need.who_can_act} to act.</p>
      )}
    </div>
  )
}

export function HumanNeedActions({ card, canEdit }: { card: Card; canEdit: boolean }) {
  const need = card.human_need
  const { run, busy } = useRun()
  const [asking, setAsking] = useState(false)
  const [text, setText] = useState('')
  if (!need) {
    return null
  }

  async function approve() {
    await run(() => api.post(`/api/tickets/${seg(card.key)}/human-approve`, {}), card.key + ' is in review, waiting for CI.')
  }

  async function ask(event: FormEvent) {
    event.preventDefault()
    if (text.trim() === '') {
      return
    }
    const done = await run(
      () => api.post(`/api/tickets/${seg(card.key)}/human-changes`, { text: text.trim() }),
      card.key + ' is back in to do.',
    )
    if (done !== undefined) {
      setText('')
      setAsking(false)
    }
  }

  if (need.kind === 'approve_work' && canEdit) {
    return (
      <div className="human-need-actions">
        <button type="button" disabled={busy} onClick={() => void approve()}>Approve</button>
        {!asking ? (
          <button type="button" className="secondary" disabled={busy} onClick={() => setAsking(true)}>Ask for changes</button>
        ) : (
          <form className="requeue" onSubmit={(e) => void ask(e)}>
            <textarea
              id={'changes-' + card.key}
              rows={3}
              required
              placeholder="What should change. The next agent reads this."
              aria-label="What should change"
              value={text}
              onChange={(e) => setText(e.target.value)}
            />
            <button type="submit" disabled={busy || text.trim() === ''}>Ask for changes</button>
            <button type="button" className="ghost" disabled={busy} onClick={() => { setAsking(false); setText('') }}>Cancel</button>
          </form>
        )}
      </div>
    )
  }
  return null
}
