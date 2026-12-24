// The board: banners, filters, columns (including Human approval), and the ticket, import and stop dialogs. Polls every 10 s,
// since agents pick up tickets at any time.

import { useCallback, useEffect, useLayoutEffect, useRef, useState, type DragEvent, type FormEvent } from 'react'
import { useQuery } from '@tanstack/react-query'
import { Link, useLocation, useNavigate, useParams, useSearchParams } from 'react-router-dom'
import { api, messageOf, seg } from '../api'
import { BoardFilters } from '../components/BoardFilters'
import { DesignBanner } from '../components/Design'
import { Dialog } from '../components/Dialog'
import { GetStarted } from '../components/GetStarted'
import { MoreMenu } from '../components/MoreMenu'
import { Shell } from '../components/Shell'
import { useMyAgent, useNarrow, useSession, useTitle } from '../hooks'
import type { Board, Card, JoinRequest, ProjectAgents } from '../types'
import { useRun } from '../useRun'
import { useDesign } from '../design'
import { CardView } from './Card'
import { ImportDialog } from './ImportDialog'
import { EpicDialog } from './EpicDialog'
import { TicketDialog } from './TicketDialog'
import { TicketView } from './TicketView'

/** Scroll a card inside its column. The page and the board stay put, aside from bringing the column into view sideways. */
function scrollCardInColumn(el: HTMLElement) {
  const column = el.closest('.column')
  if (column instanceof HTMLElement) {
    const colRect = column.getBoundingClientRect()
    const elRect = el.getBoundingClientRect()
    const next = column.scrollTop + (elRect.top - colRect.top) - (column.clientHeight / 2) + (elRect.height / 2)
    column.scrollTo({ top: Math.max(0, next) })
    const board = column.closest('.board')
    if (board instanceof HTMLElement) {
      const boardRect = board.getBoundingClientRect()
      const nextCol = column.getBoundingClientRect()
      if (nextCol.left < boardRect.left) {
        board.scrollLeft -= boardRect.left - nextCol.left
      } else if (nextCol.right > boardRect.right) {
        board.scrollLeft += nextCol.right - boardRect.right
      }
    }
  }
  window.scrollTo(0, 0)
  document.documentElement.scrollTop = 0
  document.body.scrollTop = 0
}

/** Where a dragged card should land: insert-before or insert-after the target, as a 1-based place. */
function dropPosition(fromPos: number, targetPos: number, after: boolean): number {
  if (fromPos === targetPos) {
    return fromPos
  }
  if (!after) {
    return fromPos < targetPos ? targetPos - 1 : targetPos
  }
  return fromPos < targetPos ? targetPos : targetPos + 1
}

export function BoardPage() {
  const projectId = Number(useParams().id)
  const [params] = useSearchParams()
  const epic = params.get('epic') ?? ''
  const editKey = params.get('edit') ?? ''
  const formOpen = params.get('form') === '1'
  const isNew = params.get('new') === '1'
  const bugOf = params.get('bug_of') ?? ''
  const [importOpen, setImportOpen] = useState(false)
  const [epicOpen, setEpicOpen] = useState(false)
  const [stopKey, setStopKey] = useState('')
  const [showAllDone, setShowAllDone] = useState(false)
  const [menuKey, setMenuKey] = useState('')
  const [dragKey, setDragKey] = useState('')
  const [dropHint, setDropHint] = useState<{ key: string; after: boolean } | null>(null)
  const narrow = useNarrow()
  const [activeColumn, setActiveColumn] = useState('')
  const pickedColumn = useRef(false)
  const location = useLocation()
  const navigate = useNavigate()
  const { run } = useRun()
  // Keep the 10-second refresh from closing an open menu or interrupting a drag.
  const holdRefresh = menuKey !== '' || dragKey !== ''

  const board = useQuery({
    queryKey: ['board', projectId, epic],
    queryFn: () => api.get<Board>(`/api/projects/${projectId}/board`, { epic }),
    enabled: projectId > 0,
    // Agents pick up tickets at any time: refresh so the board, heartbeat ages and stale flags stay current.
    refetchInterval: holdRefresh ? false : 10_000,
    refetchOnWindowFocus: !holdRefresh,
    placeholderData: (prev) => prev,
  })
  const data = board.data
  // Ticket search looks at the whole board, even while an epic filter hides some cards.
  const allTicketsBoard = useQuery({
    queryKey: ['board', projectId, ''],
    queryFn: () => api.get<Board>(`/api/projects/${projectId}/board`, { epic: '' }),
    enabled: projectId > 0 && epic !== '',
    refetchInterval: holdRefresh ? false : 10_000,
    refetchOnWindowFocus: !holdRefresh,
    placeholderData: (prev) => prev,
  })
  const project = data?.project
  // While the design ticket is open, every other to-do ticket waits on it (the server hands out only that one).
  const design = useDesign(projectId).data?.design
  const designKey = design?.state === 'pending' ? design.ticket_key ?? '' : ''
  const epicRow = data && data.epic_filter !== '' ? data.epics.find((e) => e.id === data.epic_filter) : undefined
  useTitle(project ? (editKey !== '' ? editKey + ' · ' : isNew ? 'New ticket · ' : epicRow ? epicRow.name + ' · ' : '') + project.name : '')

  // Scroll to #card-KEY once the card is on the page, then drop the fragment so later board updates
  // do not pull the viewport back to that card (:target anchoring while the hash stays in the URL).
  const hash = location.hash
  const loaded = data !== undefined
  const cardAnchorBoard = (data?.columns ?? []).flatMap((col) => col.tickets.map((t) => t.key)).join('\0')
  const scrolledToHash = useRef('')
  useLayoutEffect(() => {
    if (!hash.startsWith('#card-') && !hash.startsWith('#answer-')) {
      scrolledToHash.current = ''
      return
    }
    const keepPageStill = () => {
      window.scrollTo(0, 0)
      document.documentElement.scrollTop = 0
      document.body.scrollTop = 0
    }
    keepPageStill()
    const q = new URLSearchParams(location.search)
    if (q.has('edit') || q.has('new') || q.has('bug_of') || q.has('form')) {
      q.delete('edit')
      q.delete('new')
      q.delete('bug_of')
      q.delete('form')
      scrolledToHash.current = ''
      const search = q.toString()
      navigate(
        { pathname: location.pathname, search: search === '' ? '' : '?' + search, hash },
        { replace: true },
      )
      return
    }
    if (!loaded || scrolledToHash.current === hash) {
      return
    }
    const id = decodeURIComponent(hash.slice(1))
    const cardKey = id.startsWith('answer-') ? id.slice('answer-'.length) : id.startsWith('card-') ? id.slice('card-'.length) : ''
    if (narrow && cardKey !== '') {
      const status = (data?.columns ?? []).flatMap((col) => col.tickets).find((t) => t.key === cardKey)?.status
      if (status && status !== activeColumn) {
        pickedColumn.current = true
        setActiveColumn(status)
        return
      }
    }
    const el = document.getElementById(id)
    if (!el) {
      return
    }
    scrolledToHash.current = hash
    scrollCardInColumn(el)
    if (id.startsWith('answer-')) {
      el.focus({ preventScroll: true })
    }
    navigate({ pathname: location.pathname, search: location.search, hash: '' }, { replace: true })
    keepPageStill()
    window.requestAnimationFrame(keepPageStill)
    window.setTimeout(keepPageStill, 0)
    window.setTimeout(keepPageStill, 50)
    window.setTimeout(keepPageStill, 200)
  }, [hash, loaded, cardAnchorBoard, location.pathname, location.search, navigate, narrow, activeColumn, data])

  function setQuery(next: Record<string, string>, hashKey = '') {
    const q = new URLSearchParams()
    if (epic !== '') {
      q.set('epic', epic)
    }
    for (const [k, v] of Object.entries(next)) {
      q.set(k, v)
    }
    const search = q.toString()
    navigate({ pathname: location.pathname, search: search === '' ? '' : '?' + search, hash: hashKey === '' ? '' : '#card-' + encodeURIComponent(hashKey) })
  }

  const statusByKey: Record<string, string> = {}
  for (const col of data?.columns ?? []) {
    for (const t of col.tickets) {
      statusByKey[t.key] = t.status
    }
  }

  useEffect(() => {
    pickedColumn.current = false
    setActiveColumn('')
  }, [projectId, epic])

  useEffect(() => {
    if (!data) {
      return
    }
    if (pickedColumn.current && data.columns.some((col) => col.status === activeColumn)) {
      return
    }
    const first = data.columns.find((col) => col.tickets.length > 0) ?? data.columns[0]
    if (first && first.status !== activeColumn) {
      setActiveColumn(first.status)
    }
  }, [data, activeColumn])

  const canEdit = data?.can_edit ?? false
  const canPropose = data?.can_propose ?? false
  const session = useSession()
  const mine = useMyAgent(true)
  const userId = session.data?.user?.id ?? 0
  const joinRequests = useQuery({
    queryKey: ['requests', projectId],
    queryFn: () => api.get<{ requests: JoinRequest[] }>(`/api/projects/${projectId}/requests`),
    enabled: canEdit && projectId > 0,
  })

  const closeMenu = useCallback(() => setMenuKey(''), [])
  const openMenu = useCallback((key: string) => setMenuKey(key), [])

  const endDrag = useCallback(() => {
    setDragKey('')
    setDropHint(null)
  }, [])

  async function placeCard(fromKey: string, position: number) {
    if (fromKey === '') {
      return
    }
    await run(() => api.post(`/api/tickets/${seg(fromKey)}/move`, { direction: 'place', position: String(position) }))
  }

  function ticketsInColumn(status: string): Card[] {
    return data?.columns.find((col) => col.status === status)?.tickets ?? []
  }

  function onDropOnCard(fromKey: string, targetKey: string, after: boolean) {
    const from = (data?.columns ?? []).flatMap((col) => col.tickets).find((t) => t.key === fromKey)
    const target = (data?.columns ?? []).flatMap((col) => col.tickets).find((t) => t.key === targetKey)
    endDrag()
    if (!from || !target || from.status !== target.status || from.key === target.key || !from.movable) {
      return
    }
    const col = ticketsInColumn(from.status)
    const fromPos = col.findIndex((t) => t.key === from.key) + 1
    const targetPos = col.findIndex((t) => t.key === target.key) + 1
    if (fromPos < 1 || targetPos < 1) {
      return
    }
    void placeCard(fromKey, dropPosition(fromPos, targetPos, after))
  }

  function onDropOnColumn(event: DragEvent<HTMLElement>, status: string) {
    event.preventDefault()
    if (event.target instanceof Element && event.target.closest('.card')) {
      return
    }
    const fromKey = event.dataTransfer.getData('text/plain') || dragKey
    const from = ticketsInColumn(status).find((t) => t.key === fromKey)
    const size = ticketsInColumn(status).length
    endDrag()
    if (!from || !from.movable || size === 0) {
      return
    }
    void placeCard(fromKey, size)
  }
  const actions = project ? (
    canEdit
      ? <OwnerControls onImport={() => setImportOpen(true)} onEpic={() => setEpicOpen(true)} onAdd={() => setQuery({ new: '1' })} />
      : canPropose ? <MemberControls onImport={() => setImportOpen(true)} onEpic={() => setEpicOpen(true)} onAdd={() => setQuery({ new: '1' })} /> : undefined
  ) : undefined

  return (
    <Shell projectId={projectId} section="board" actions={actions}>
      {board.isError && <p className="banner" role="alert">{messageOf(board.error)}</p>}
      {board.isPending && <p className="lede">Loading…</p>}
      {data && (
        <>
          {data.runner_error !== '' && <p className="banner" role="alert">{data.runner_error}</p>}
          {data.checkout_problems.map((p) => (
            <p className="banner" role="alert" key={p.field}>{p.message} <Link to={`/projects/${projectId}/settings/advanced`}>Open project settings</Link>.</p>
          ))}
          {epicRow ? (
            <header className="epic-banner">
              <p className="epic-kicker"><Link to={`/projects/${projectId}/board`}>Board</Link></p>
              <div className="epic-title">
                <span className="epic-link" data-hue={epicRow.hue}>{epicRow.id}</span>
                <h1>{epicRow.name}</h1>
              </div>
              {epicRow.description !== '' && <p className="lede">{epicRow.description}</p>}
              <p className="epic-progress">{epicRow.done} of {epicRow.total} done</p>
            </header>
          ) : (
            <h1 className="visually-hidden">{data.project.name} board</h1>
          )}
          {userId > 0 && !mine.isPending && (
            <GetStarted
              userId={userId}
              hasProject
              hasAgent={mine.data?.connected === true}
              hasTicket={data.total > 0}
              projectId={projectId}
              canAddTicket={canEdit || canPropose}
            />
          )}
          <SetupNotice
            projectId={projectId}
            missingRepo={data.project.github_repo === '' || data.directory_missing}
            missingDesign={design?.state === 'missing' && design.has_repo}
            noAgent={(data.agents?.connected ?? 0) === 0}
            canEdit={canEdit}
          />
          {(data.agents?.connected ?? 0) > 0 && <AgentsBar agents={data.agents} />}
          <BoardFilters
            projectId={projectId}
            epics={data.epics}
            epicFilter={data.epic_filter}
            tickets={(epic !== '' ? (allTicketsBoard.data ?? data) : data).columns.flatMap((col) => col.tickets.map((t) => ({ key: t.key, summary: t.summary })))}
            onOpenTicket={(key) => setQuery({ edit: key })}
          />
          {design && <DesignBanner projectId={projectId} design={design} />}
          <NeedsYou
            projectId={projectId}
            columns={data.columns}
            canEdit={canEdit}
            pendingProposals={canEdit ? (data.pending_proposals ?? 0) : 0}
            joinRequests={canEdit ? (joinRequests.data?.requests ?? []) : []}
          />
          {data.total === 0 && <p className="lede">{canEdit ? 'No tickets yet. Use Add ticket, or import a work items file from More.' : canPropose ? 'No tickets yet. Use Propose a ticket.' : 'No tickets yet.'}</p>}
          {narrow && (
            <nav className="board-switch" aria-label="Columns">
              {data.columns.map((col) => (
                <button
                  key={col.status}
                  type="button"
                  className={activeColumn === col.status ? 'current' : undefined}
                  aria-current={activeColumn === col.status ? 'true' : undefined}
                  onClick={() => {
                    pickedColumn.current = true
                    setActiveColumn(col.status)
                  }}
                >
                  {col.label} <span className="count">{col.count}</span>
                </button>
              ))}
            </nav>
          )}
          <div className={(data.epic_filter !== '' ? 'board has-epic' : 'board') + (narrow ? ' board-one' : '')}>
            {data.columns.map((col) => {
              const empty = col.tickets.length === 0
              const doneCapped = col.status === 'done' && !showAllDone && col.tickets.length > DONE_PREVIEW
              const visible = doneCapped ? col.tickets.slice(0, DONE_PREVIEW) : col.tickets
              const shown = !narrow || activeColumn === '' || activeColumn === col.status
              return (
              <section
                key={col.status}
                className={'column column-' + col.status + (empty ? ' column-empty' : '') + (shown ? '' : ' column-inactive')}
                hidden={!shown}
                aria-label={col.label}
                onDragOver={canEdit && data.epic_filter === '' && col.status !== 'in_progress' ? (e) => { e.preventDefault(); e.dataTransfer.dropEffect = 'move' } : undefined}
                onDrop={canEdit && data.epic_filter === '' && col.status !== 'in_progress' ? (e) => onDropOnColumn(e, col.status) : undefined}
              >
                <h2><span className="status-dot" aria-hidden="true"></span><span className="column-name">{col.label}</span> <span className="count">{col.count}</span></h2>
                {!empty && col.status === 'todo' && (
                  <p className="hint">
                    {data.epic_filter === ''
                      ? 'Runs in this order once dependencies are done. Review feedback stays first.'
                      : <>Reorder this column on the <Link to={`/projects/${projectId}/board`}>board</Link>.</>}
                  </p>
                )}
                {visible.map((card) => (
                  <CardView
                    key={card.key}
                    card={designKey !== '' && card.status === 'todo' && card.key !== designKey && !card.blockers.some((b) => b.key === designKey)
                      ? { ...card, blockers: [{ key: designKey, status: statusByKey[designKey] ?? 'todo' }, ...card.blockers] }
                      : card}
                    projectId={projectId}
                    onOpen={(key) => setQuery({ edit: key })}
                    canEdit={canEdit}
                    menuOpen={menuKey === card.key}
                    onMenuOpen={(key) => { if (key === '') closeMenu(); else openMenu(key) }}
                    dragging={dragKey === card.key}
                    dropHint={dropHint?.key === card.key ? (dropHint.after ? 'after' : 'before') : ''}
                    onDragStart={setDragKey}
                    onDragEnd={endDrag}
                    onDragOverCard={(key, after) => setDropHint({ key, after })}
                    onDropOnCard={onDropOnCard}
                  />
                ))}
                {doneCapped && (
                  <button type="button" className="secondary show-all-done" onClick={() => setShowAllDone(true)}>Show all</button>
                )}
              </section>
              )
            })}
          </div>
        </>
      )}
      {editKey !== '' && !formOpen && !isNew && projectId > 0 && (
        <TicketView
          ticketKey={editKey}
          projectId={projectId}
          statusByKey={statusByKey}
          glossary={data?.glossary ?? {}}
          canEdit={canEdit}
          canPropose={canPropose}
          onClose={() => setQuery({}, editKey)}
          onEdit={(key) => setQuery({ edit: key, form: '1' })}
          onStop={setStopKey}
          onReportBug={(key) => setQuery({ new: '1', bug_of: key })}
        />
      )}
      {(canEdit || canPropose) && ((editKey !== '' && formOpen) || isNew) && projectId > 0 && (
        <TicketDialog
          key={editKey + '|' + (isNew ? 'new' : '') + '|' + bugOf}
          projectId={projectId}
          editKey={isNew ? '' : editKey}
          epic={epic}
          bugOf={isNew ? bugOf : ''}
          onClose={(saved) => setQuery({}, saved ?? editKey)}
          onReportBug={(key) => setQuery({ new: '1', bug_of: key })}
          mode={canEdit ? 'direct' : 'propose'}
        />
      )}
      {(canEdit || canPropose) && importOpen && <ImportDialog projectId={projectId} propose={!canEdit} onClose={() => setImportOpen(false)} />}
      {(canEdit || canPropose) && epicOpen && <EpicDialog projectId={projectId} propose={canPropose && !canEdit} onClose={() => setEpicOpen(false)} />}
      {stopKey !== '' && <StopDialog ticketKey={stopKey} onClose={() => setStopKey('')} />}
    </Shell>
  )
}

const DONE_PREVIEW = 10

/** An owner's buttons: import tickets or add one. Agents pick up work on their own: there is no start or stop. */
const STATE_WORDS: Record<string, string> = { active: 'working', idle: 'idle', limited: 'token budget reached' }

interface NeedRow {
  key: string
  text: string
  to?: string
  answerKey?: string
  cardKey?: string
}

/** Tickets and owner chores that wait for this person. Hidden when the list is empty. */
function NeedsYou({ projectId, columns, canEdit, pendingProposals, joinRequests }: {
  projectId: number
  columns: Board['columns']
  canEdit: boolean
  pendingProposals: number
  joinRequests: JoinRequest[]
}) {
  const rows: NeedRow[] = []
  const tickets: Card[] = columns.flatMap((col) => col.tickets)
  for (const card of tickets) {
    if (card.status === 'need_help' && card.can_answer) {
      rows.push({ key: 'blocked-' + card.key, text: card.key + ' needs an answer', answerKey: card.key })
    }
  }
  if (canEdit) {
    for (const card of tickets) {
      if (card.status === 'human_approval') {
        rows.push({ key: 'approve-' + card.key, text: 'Approve ' + card.key + ' for review', cardKey: card.key })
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
            {row.to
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

/** One setup problem at a time, most important first, with the button that fixes it. */
function SetupNotice({ projectId, missingRepo, missingDesign, noAgent, canEdit }: {
  projectId: number
  missingRepo: boolean
  missingDesign: boolean
  noAgent: boolean
  canEdit: boolean
}) {
  if (missingRepo) {
    return (
      <p className="banner setup-banner" role="status">
        This project has no repository yet.{' '}
        {canEdit
          ? <Link className="button-link" to={`/projects/${projectId}/settings`}>Set the repository</Link>
          : <Link className="button-link" to={`/projects/${projectId}/settings`}>Open settings</Link>}
      </p>
    )
  }
  if (missingDesign) {
    return (
      <p className="banner setup-banner" role="status">
        This project has no design theme yet.{' '}
        {canEdit
          ? <Link className="button-link" to={`/projects/${projectId}/settings/design`}>Set up the design</Link>
          : <Link className="button-link" to={`/projects/${projectId}/settings/design`}>Propose a design</Link>}
      </p>
    )
  }
  if (noAgent) {
    return (
      <p className="banner setup-banner" role="status">
        No agent is connected.{' '}
        <Link className="button-link" to="/connect">Connect an agent</Link>
      </p>
    )
  }
  return null
}

/** How many trun agents are connected to the project, and what they are doing. */
function AgentsBar({ agents }: { agents: ProjectAgents | undefined }) {
  if (!agents) {
    return null
  }
  if (agents.connected === 0) {
    return (
      <p className="agents-bar agents-none">
        No agent connected. Members start one with <code>trun work</code> (<Link to="/connect">Connect your agent</Link>); until then nothing is implemented or reviewed.
      </p>
    )
  }
  return (
    <details className="agents-bar">
      <summary>
        <strong>{agents.connected} {agents.connected === 1 ? 'agent' : 'agents'} connected</strong>
        <span className="agents-count agents-active">{agents.active} working</span>
        <span className="agents-count agents-idle">{agents.idle} idle</span>
        {agents.limited > 0 && <span className="agents-count agents-limited" title="Their owner's token budget is reached: they only merge until it resets">{agents.limited} paused by the token budget</span>}
      </summary>
      <ul>
        {agents.agents.map((a) => (
          <li key={a.user_id + a.machine + a.agent}>
            <strong>{a.login}</strong> · {a.agent} on {a.machine}: <span className={'agents-' + a.state}>{STATE_WORDS[a.state]}</span>
            {a.jobs.length > 0 && <> ({a.jobs.map((j) => j.kind + ' ' + j.key).join(', ')})</>}
          </li>
        ))}
      </ul>
    </details>
  )
}

function AddTicketButton({ label, onAdd }: { label: string; onAdd: () => void }) {
  return (
    <button type="button" className="create-btn" onClick={onAdd}>
      <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 16 16" width="16" height="16" aria-hidden="true" focusable="false"><path d="M8 3v10M3 8h10" fill="none" stroke="currentColor" strokeWidth="1.75" strokeLinecap="round" /></svg>
      {label}
    </button>
  )
}

function OwnerControls({ onImport, onEpic, onAdd }: { onImport: () => void; onEpic: () => void; onAdd: () => void }) {
  return (
    <>
      <AddTicketButton label="Add ticket" onAdd={onAdd} />
      <MoreMenu>
        <button type="button" role="menuitem" className="text" onClick={onImport}>Import</button>
        <button type="button" role="menuitem" className="text" onClick={onEpic}>Add epic</button>
      </MoreMenu>
    </>
  )
}

/** A member's buttons: propose a ticket or an import. */
function MemberControls({ onImport, onEpic, onAdd }: { onImport: () => void; onEpic: () => void; onAdd: () => void }) {
  return (
    <>
      <AddTicketButton label="Propose a ticket" onAdd={onAdd} />
      <MoreMenu>
        <button type="button" role="menuitem" className="text" title="Propose an import. An owner approves it." onClick={onImport}>Import</button>
        <button type="button" role="menuitem" className="text" title="Propose an epic. An owner approves it." onClick={onEpic}>Add epic</button>
      </MoreMenu>
    </>
  )
}

function StopDialog({ ticketKey, onClose }: { ticketKey: string; onClose: () => void }) {
  const { run, busy } = useRun()

  async function stop(event: FormEvent) {
    event.preventDefault()
    // Either way the dialog closes: the board shows the notice or the error.
    await run(() => api.post(`/api/tickets/${seg(ticketKey)}/stop`), ticketKey + ' is back in to do.')
    onClose()
  }

  return (
    <Dialog title="Stop this ticket?" onClose={onClose}>
      <form className="modal-form" onSubmit={(e) => void stop(e)}>
        <div className="modal-body">
          <p>The agent stops now and <strong>{ticketKey}</strong> goes back to to do. The conversation is kept. If this project is still running, the ticket can be picked up again.</p>
          <div className="modal-actions">
            <button type="button" className="ghost" onClick={onClose} data-autofocus>Cancel</button>
            <button type="submit" className="danger" disabled={busy}>Stop and send back to To do</button>
          </div>
        </div>
      </form>
    </Dialog>
  )
}
