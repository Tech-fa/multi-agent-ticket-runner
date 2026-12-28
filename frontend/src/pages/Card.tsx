// One board card: title, key, priority, epic, who is working, what it waits on, the pull request,
// and the blocked note. Actions live in the "..." menu; clicking the card opens the ticket.

import { useEffect, useRef, useState, type DragEvent, type KeyboardEvent, type MouseEvent } from 'react'
import { useQuery } from '@tanstack/react-query'
import { Link } from 'react-router-dom'
import { api, seg } from '../api'
import { HelpReady } from '../components/HelpReady'
import { NeedHelp } from '../components/NeedHelp'
import { suggestedReply } from '../helpSteps'
import { priorityLabel } from '../priority'
import { statusLabel } from '../statusLabel'
import type { Card, Member } from '../types'
import { useRun } from '../useRun'
import { JobLine } from './JobLine'

function statusText(status: string): string {
  return statusLabel(status)
}

interface CardProps {
  card: Card
  projectId: number
  onOpen: (key: string) => void
  canEdit: boolean
  menuOpen: boolean
  onMenuOpen: (key: string) => void
  dragging: boolean
  dropHint: 'before' | 'after' | ''
  onDragStart: (key: string) => void
  onDragEnd: () => void
  onDragOverCard: (key: string, after: boolean) => void
  onDropOnCard: (fromKey: string, targetKey: string, after: boolean) => void
}

function interactiveTarget(target: EventTarget | null): boolean {
  return target instanceof Element && target.closest('a, button, input, textarea, select, label, summary, .card-menu') !== null
}

export function CardView({
  card, projectId, onOpen, canEdit, menuOpen, onMenuOpen, dragging, dropHint,
  onDragStart, onDragEnd, onDragOverCard, onDropOnCard,
}: CardProps) {
  const { run, busy } = useRun()
  const readyReply = (card.help_ready?.reply ?? '').trim()
  const suggested = readyReply !== '' ? readyReply : suggestedReply(card.help_reply)
  const [seen, setSeen] = useState(suggested)
  const [draft, setDraft] = useState<string | null>(null)
  if (suggested !== seen) {
    setSeen(suggested)
    setDraft(null)
  }
  const answer = draft ?? suggested
  const fileInput = useRef<HTMLInputElement>(null)
  const dragged = useRef(false)
  const board = `/projects/${projectId}/board`
  const inProgress = card.status === 'in_progress'
  const movable = canEdit && !!card.movable
  const assignable = canEdit && card.status !== 'done' && card.project_id > 0
  const canAddFiles = canEdit && !inProgress
  const showMenu = movable || assignable || canAddFiles

  async function requeue() {
    const done = await run(() => api.post(`/api/tickets/${seg(card.key)}/requeue`, { answer }), card.key + ' is back in to do.')
    if (done !== undefined) {
      setDraft('')
    }
  }

  async function addFiles(files: FileList | null) {
    if (!files || files.length === 0) {
      return
    }
    const form = new FormData()
    for (const file of Array.from(files)) {
      form.append('files', file)
    }
    await run(() => api.post(`/api/tickets/${seg(card.key)}/files`, form), 'Added ' + files.length + (files.length === 1 ? ' file' : ' files') + ' to ' + card.key + '.')
    if (fileInput.current) {
      fileInput.current.value = ''
    }
  }

  function openCard() {
    if (dragged.current) {
      dragged.current = false
      return
    }
    onOpen(card.key)
  }

  function onCardClick(event: MouseEvent<HTMLElement>) {
    if (interactiveTarget(event.target)) {
      return
    }
    openCard()
  }

  function onCardKey(event: KeyboardEvent<HTMLElement>) {
    if (event.target !== event.currentTarget) {
      return
    }
    if (event.key === 'Enter' || event.key === ' ') {
      event.preventDefault()
      onOpen(card.key)
    }
  }

  function handleDragStart(event: DragEvent<HTMLElement>) {
    if (!movable || interactiveTarget(event.target)) {
      event.preventDefault()
      return
    }
    dragged.current = true
    event.dataTransfer.setData('text/plain', card.key)
    event.dataTransfer.effectAllowed = 'move'
    onDragStart(card.key)
  }

  function handleDragOver(event: DragEvent<HTMLElement>) {
    if (!movable) {
      return
    }
    event.preventDefault()
    event.dataTransfer.dropEffect = 'move'
    const rect = event.currentTarget.getBoundingClientRect()
    onDragOverCard(card.key, event.clientY > rect.top + rect.height / 2)
  }

  function handleDrop(event: DragEvent<HTMLElement>) {
    if (!movable) {
      return
    }
    event.preventDefault()
    event.stopPropagation()
    const fromKey = event.dataTransfer.getData('text/plain')
    const rect = event.currentTarget.getBoundingClientRect()
    onDropOnCard(fromKey, card.key, event.clientY > rect.top + rect.height / 2)
  }

  const className = [
    'card',
    dragging ? 'card-dragging' : '',
    dropHint === 'before' ? 'card-drop-before' : '',
    dropHint === 'after' ? 'card-drop-after' : '',
    movable ? 'card-movable' : '',
  ].filter(Boolean).join(' ')

  return (
    <article
      className={className}
      id={'card-' + card.key}
      tabIndex={0}
      aria-label={card.key + ': ' + card.summary}
      draggable={movable}
      onClick={onCardClick}
      onKeyDown={onCardKey}
      onDragStart={handleDragStart}
      onDragEnd={() => { onDragEnd(); window.setTimeout(() => { dragged.current = false }, 0) }}
      onDragOver={handleDragOver}
      onDrop={handleDrop}
    >
      <div className="card-head">
        <span className="key">{card.key}</span>
        {showMenu && (
          <CardMenu
            card={card}
            projectId={projectId}
            open={menuOpen}
            busy={busy}
            movable={movable}
            assignable={assignable}
            canAddFiles={canAddFiles}
            onOpen={() => onMenuOpen(card.key)}
            onClose={() => onMenuOpen('')}
            onAddFiles={() => fileInput.current?.click()}
          />
        )}
      </div>
      {canAddFiles && (
        <input
          ref={fileInput}
          type="file"
          multiple
          className="visually-hidden"
          tabIndex={-1}
          aria-hidden="true"
          onChange={(e) => void addFiles(e.target.files)}
          disabled={busy}
        />
      )}
      <span className="summary">{card.summary}</span>
      {(card.epic !== '' || card.priority !== '') && (
        <div className="card-meta">
          {card.epic !== '' && (
            <Link
              className="epic-link"
              data-hue={card.epic_hue ?? 7}
              to={`${board}?epic=${encodeURIComponent(card.epic)}`}
              title={card.epic + (card.epic_description !== '' ? ' — ' + card.epic_description : '')}
            >{card.epic_name}</Link>
          )}
          {card.priority !== '' && <span className={['must', 'should', 'could'].includes(card.priority) ? 'chip chip-' + card.priority : 'chip'}>{priorityLabel(card.priority)}</span>}
        </div>
      )}
      {card.blockers.length > 0 ? (
        <p className="waiting">Waiting on {card.blockers.map((b, i) => (
          <span key={b.key}>{i > 0 && ', '}<Link to={`${board}#card-${encodeURIComponent(b.key)}`}>{b.key}</Link> ({statusText(b.status)})</span>
        ))}</p>
      ) : card.depends_on.length > 0 && (
        <p className="deps">Depends on {card.depends_on.map((k, i) => (
          <span key={k}>{i > 0 && ', '}<Link to={`${board}#card-${encodeURIComponent(k)}`}>{k}</Link></span>
        ))}</p>
      )}
      {inProgress && card.claim && <JobLine who={card.claim} verb="is implementing" />}
      {card.status === 'in_review' && card.reviewer && <JobLine who={card.reviewer} verb="is reviewing" />}
      {card.status === 'in_review' && !card.reviewer && (card.review_wait ?? '') !== '' && (
        <p className="review-wait">{card.review_wait}</p>
      )}
      {(card.owner_wait_note ?? '') !== '' && (
        <p className="review-wait">{card.owner_wait_note}</p>
      )}
      {card.assignee && !card.claim && !card.reviewer && (
        <p className="deps" title="Assigned: this member's agent gets it first">for {card.assignee.login}</p>
      )}
      {card.status === 'need_help' && (card.blocked_from_label ?? '') !== '' && (
        <p className="blocked-from">Needs human, from {card.blocked_from_label}</p>
      )}
      {card.status === 'need_help' && ((card.help_steps ?? '') !== '' || card.help_note !== '') && (
        <NeedHelp steps={card.help_steps ?? ''} note={card.help_note} compact />
      )}
      {card.status === 'need_help' && card.help_ready && (
        <HelpReady ready={card.help_ready} />
      )}
      {canEdit && card.status === 'human_approval' && (
        <div className="requeue">
          <button type="button" disabled={busy} onClick={() => void run(() => api.post(`/api/tickets/${seg(card.key)}/human-approve`, {}))}>Approve for review</button>
        </div>
      )}
      {card.status === 'need_help' && (card.can_answer ?? canEdit) && (
        <form className="requeue" onSubmit={(e) => { e.preventDefault(); void requeue() }}>
          <textarea
            id={'answer-' + card.key}
            rows={3}
            placeholder="What is missing: the decision, the access, the fix. Whoever picks it up next reads it."
            aria-label="Details for whoever picks it up next"
            value={answer}
            onChange={(e) => setDraft(e.target.value)}
          />
          <button type="submit" disabled={busy}>{card.help_ready ? 'Move to to-do' : 'Add details and send back to To do'}</button>
        </form>
      )}
      {card.status === 'need_help' && !(card.can_answer ?? canEdit) && (
        <p className="hint">Waiting for a project owner{card.blocked_for ? ' or ' + card.blocked_for.login : ''} to answer.</p>
      )}
      {card.prs.length > 0 && (
        <div className="card-foot">
          <span className="prs">
            {card.prs.map((pr, i) => pr.url !== null
              ? <a key={i} href={pr.url} title={pr.host !== '' ? pr.host : undefined} target="_blank" rel="noopener noreferrer">{pr.label}</a>
              : <span key={i}>{pr.label}</span>)}
          </span>
        </div>
      )}
    </article>
  )
}

function CardMenu({ card, projectId, open, busy, movable, assignable, canAddFiles, onOpen, onClose, onAddFiles }: {
  card: Card
  projectId: number
  open: boolean
  busy: boolean
  movable: boolean
  assignable: boolean
  canAddFiles: boolean
  onOpen: () => void
  onClose: () => void
  onAddFiles: () => void
}) {
  const { run } = useRun()
  const root = useRef<HTMLDivElement>(null)
  const [assignOpen, setAssignOpen] = useState(false)
  const members = useQuery({
    queryKey: ['members', projectId],
    queryFn: () => api.get<{ members: Member[] }>(`/api/projects/${projectId}/members`),
    enabled: open && assignable,
  })

  useEffect(() => {
    if (!open) {
      return
    }
    function onDoc(event: Event) {
      if (root.current && event.target instanceof Node && !root.current.contains(event.target)) {
        onClose()
      }
    }
    function onKey(event: globalThis.KeyboardEvent) {
      if (event.key === 'Escape') {
        onClose()
      }
    }
    document.addEventListener('mousedown', onDoc)
    document.addEventListener('keydown', onKey)
    return () => {
      document.removeEventListener('mousedown', onDoc)
      document.removeEventListener('keydown', onKey)
    }
  }, [open, onClose])

  const move = (direction: 'up' | 'down' | 'place', pos?: string) =>
    run(() => api.post(`/api/tickets/${seg(card.key)}/move`, pos === undefined ? { direction } : { direction, position: pos }))

  async function assign(userId: string) {
    await run(() => api.put(`/api/tickets/${seg(card.key)}/assignee`, { user_id: userId === '' ? null : Number(userId) }))
    onClose()
  }

  const list = members.data?.members ?? []
  const current = card.assignee ? String(card.assignee.id) : ''

  return (
    <div className="card-menu" ref={root}>
      <button
        type="button"
        className="card-menu-btn"
        aria-label={'Actions for ' + card.key}
        aria-haspopup="menu"
        aria-expanded={open}
        onClick={(e) => { e.stopPropagation(); setAssignOpen(false); if (open) onClose(); else onOpen() }}
      >⋯</button>
      {open && (
        <div className="card-menu-list" role="menu">
          {movable && (
            <>
              <button type="button" role="menuitem" className="text" disabled={busy || !card.can_move_up} onClick={() => { void move('place', '1'); onClose() }}>Move to top</button>
              <button type="button" role="menuitem" className="text" disabled={busy || !card.can_move_up} onClick={() => { void move('up'); onClose() }}>Move up</button>
              <button type="button" role="menuitem" className="text" disabled={busy || !card.can_move_down} onClick={() => { void move('down'); onClose() }}>Move down</button>
            </>
          )}
          {assignable && (
            <>
              <button type="button" role="menuitem" className="text" disabled={busy} onClick={() => setAssignOpen((v) => !v)}>Assign to</button>
              {assignOpen && (
                <div className="card-menu-assign" role="group" aria-label={'Assign ' + card.key}>
                  <button type="button" role="menuitem" className={current === '' ? 'text current' : 'text'} disabled={busy || !members.data} onClick={() => void assign('')}>Anyone</button>
                  {list.map((m) => (
                    <button
                      type="button"
                      role="menuitem"
                      key={m.user.id}
                      className={current === String(m.user.id) ? 'text current' : 'text'}
                      disabled={busy}
                      onClick={() => void assign(String(m.user.id))}
                    >{m.user.login}</button>
                  ))}
                  {card.assignee && !list.some((m) => m.user.id === card.assignee?.id) && (
                    <button type="button" role="menuitem" className="text current" disabled={busy} onClick={() => void assign(String(card.assignee!.id))}>{card.assignee.login}</button>
                  )}
                </div>
              )}
            </>
          )}
          {canAddFiles && (
            <button type="button" role="menuitem" className="text" disabled={busy} onClick={() => { onAddFiles(); onClose() }}>Add files</button>
          )}
        </div>
      )}
    </div>
  )
}
