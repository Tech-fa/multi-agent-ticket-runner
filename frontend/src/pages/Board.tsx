// The board (index.php): runner controls, banners, the epic bar, five columns, and the ticket, import and
// stop dialogs. Polls every 10 s while the project runs.

import { useEffect, useState, type FormEvent } from 'react'
import { useQuery } from '@tanstack/react-query'
import { Link, useLocation, useNavigate, useParams, useSearchParams } from 'react-router-dom'
import { api, messageOf, seg } from '../api'
import { DesignBanner } from '../components/Design'
import { Dialog } from '../components/Dialog'
import { Shell } from '../components/Shell'
import { useTitle } from '../hooks'
import type { Board, Project } from '../types'
import { useRun } from '../useRun'
import { useDesign } from '../design'
import { CardView } from './Card'
import { ImportDialog } from './ImportDialog'
import { TicketDialog } from './TicketDialog'

const RUN_TITLE = 'This project only. Other projects start and stop on their own. Up to the number set beside this can run at once. A ticket still waits until its dependencies are done.'

/** Any card held by an agent (implementing, reviewing or merging). */
function agentsAtWork(board: Board): boolean {
  return board.columns.some((c) => c.tickets.some((t) => Boolean(t.claim || t.reviewer || t.merging)))
}

export function BoardPage() {
  const projectId = Number(useParams().id)
  const [params] = useSearchParams()
  const epic = params.get('epic') ?? ''
  const editKey = params.get('edit') ?? ''
  const isNew = params.get('new') === '1'
  const bugOf = params.get('bug_of') ?? ''
  const [importOpen, setImportOpen] = useState(false)
  const [stopKey, setStopKey] = useState('')
  const location = useLocation()
  const navigate = useNavigate()

  const board = useQuery({
    queryKey: ['board', projectId, epic],
    queryFn: () => api.get<Board>(`/api/projects/${projectId}/board`, { epic }),
    enabled: projectId > 0,
    // Refresh while the server runner is on or any agent holds a job, so heartbeat ages and stale flags stay current.
    refetchInterval: (q) => (q.state.data && (q.state.data.project.runner !== 'off' || agentsAtWork(q.state.data)) ? 10_000 : false),
    placeholderData: (prev) => prev,
  })
  const data = board.data
  const project = data?.project
  // While the design ticket is open, every other to-do ticket waits on it (the server hands out only that one).
  const design = useDesign(projectId).data?.design
  const designKey = design?.state === 'pending' ? design.ticket_key ?? '' : ''
  const epicRow = data && data.epic_filter !== '' ? data.epics.find((e) => e.id === data.epic_filter) : undefined
  useTitle(project ? (editKey !== '' ? editKey + ' · ' : isNew ? 'New ticket · ' : epicRow ? epicRow.name + ' · ' : '') + project.name : '')

  // Scroll to #card-KEY once the card is on the page.
  const hash = location.hash
  const loaded = data !== undefined
  useEffect(() => {
    if (!loaded || !hash.startsWith('#card-')) {
      return
    }
    const el = document.getElementById(decodeURIComponent(hash.slice(1)))
    el?.scrollIntoView({ block: 'center' })
  }, [hash, loaded])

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

  const canEdit = data?.can_edit ?? false
  const canPropose = data?.can_propose ?? false
  const actions = project ? (
    canEdit
      ? <RunnerControls project={project} onImport={() => setImportOpen(true)} onAdd={() => setQuery({ new: '1' })} />
      : (
        <>
          <div className="runner"><p title="You are a member. The project's owners start and stop it; your ticket changes go to them for approval.">{project.runner === 'on' ? 'Running' : project.runner === 'stopping' ? 'Stopping' : 'Stopped'}</p></div>
          {canPropose && <MemberControls onImport={() => setImportOpen(true)} onAdd={() => setQuery({ new: '1' })} />}
        </>
      )
  ) : undefined

  return (
    <Shell projectId={projectId} section="board" actions={actions}>
      {board.isError && <p className="banner" role="alert">{messageOf(board.error)}</p>}
      {board.isPending && <p className="lede">Loading…</p>}
      {data && (
        <>
          {data.runner_error !== '' && <p className="banner" role="alert">{data.runner_error}</p>}
          {data.checkout_problems.map((p) => (
            <p className="banner" role="alert" key={p.field}>{p.message} <Link to={`/projects/${projectId}/settings`}>Open project settings</Link>.</p>
          ))}
          {data.directory_missing && (
            <p className="banner" role="alert">Set this project's directory before the agent can work. <Link to={`/projects/${projectId}/settings`}>Open project settings</Link>.</p>
          )}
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
          {data.epics.length > 0 && (
            <nav className="epic-bar" aria-label="Epics">
              <Link to={`/projects/${projectId}/board`} aria-current={data.epic_filter === '' ? 'page' : undefined}>All</Link>
              {data.epics.map((e) => (
                <Link
                  key={e.id}
                  to={`/projects/${projectId}/board?epic=${encodeURIComponent(e.id)}`}
                  aria-current={data.epic_filter === e.id ? 'page' : undefined}
                  title={e.description !== '' ? e.description : undefined}
                >
                  <span className="epic-link" data-hue={e.hue}>{e.id}</span> {e.name} <span className="count">{e.done}/{e.total}</span>
                </Link>
              ))}
            </nav>
          )}
          {design && <DesignBanner projectId={projectId} design={design} canEdit={canEdit} />}
          {canEdit && (data.pending_proposals ?? 0) > 0 && (
            <p className="notice" role="status">{data.pending_proposals === 1 ? 'One proposal waits' : data.pending_proposals + ' proposals wait'} for an owner. <Link to={`/projects/${projectId}/proposals`}>Open the proposals</Link>.</p>
          )}
          {data.total === 0 && <p className="lede">{canEdit ? 'No tickets yet. Use the plus button to add one, or import a work items file.' : canPropose ? 'No tickets yet. Use the plus button to propose one.' : 'No tickets yet.'}</p>}
          <div className={data.epic_filter !== '' ? 'board has-epic' : 'board'}>
            {data.columns.map((col) => (
              <section key={col.status} className={'column column-' + col.status} aria-label={col.label}>
                <h2><span className="status-dot" aria-hidden="true"></span>{col.label} <span className="count">{col.count}</span></h2>
                {col.status === 'todo' && (
                  <p className="hint">
                    {data.epic_filter === ''
                      ? 'Runs in this order once dependencies are done. Review feedback stays first.'
                      : <>Reorder this column on the <Link to={`/projects/${projectId}/board`}>board</Link>.</>}
                  </p>
                )}
                {col.tickets.length === 0 && <p className="empty">Nothing here.</p>}
                {col.tickets.map((card) => (
                  <CardView
                    key={card.key}
                    card={designKey !== '' && card.status === 'todo' && card.key !== designKey && !card.blockers.some((b) => b.key === designKey)
                      ? { ...card, blockers: [{ key: designKey, status: statusByKey[designKey] ?? 'todo' }, ...card.blockers] }
                      : card}
                    projectId={projectId}
                    columnSize={col.tickets.length}
                    statusByKey={statusByKey}
                    glossary={data.glossary}
                    onEdit={(key) => setQuery({ edit: key })}
                    onStop={setStopKey}
                    canEdit={canEdit}
                    canPropose={canPropose}
                  />
                ))}
              </section>
            ))}
          </div>
        </>
      )}
      {(canEdit || canPropose) && (editKey !== '' || isNew) && projectId > 0 && (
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
      {stopKey !== '' && <StopDialog ticketKey={stopKey} onClose={() => setStopKey('')} />}
    </Shell>
  )
}

function RunnerControls({ project, onImport, onAdd }: { project: Project; onImport: () => void; onAdd: () => void }) {
  const { run, busy } = useRun()
  const [parallel, setParallel] = useState(String(project.parallel))
  const [parallelFor, setParallelFor] = useState(project.parallel)
  if (parallelFor !== project.parallel) {
    setParallelFor(project.parallel)
    setParallel(String(project.parallel))
  }
  const base = `/api/projects/${project.id}`

  function setLimit(event: FormEvent) {
    event.preventDefault()
    void run(() => api.put(`${base}/parallel`, { parallel: Number(parallel) }), 'Up to ' + parallel + ' at a time.')
  }

  return (
    <>
      <div className="runner">
        {project.runner === 'on' && (
          <>
            <p title={RUN_TITLE}>Running</p>
            <button type="button" className="danger" disabled={busy} onClick={() => void run(() => api.post(`${base}/stop`), 'Stopping. A ticket already running will finish.')}>Stop</button>
          </>
        )}
        {project.runner === 'stopping' && (
          <>
            <p title="The ticket already running will finish. No further ticket from this project will start.">Stopping</p>
            <button type="button" className="secondary" disabled={busy} onClick={() => void run(() => api.post(`${base}/start`), 'Started.')}>Start</button>
          </>
        )}
        {project.runner === 'off' && (
          <>
            <p title={RUN_TITLE}>Stopped</p>
            <button type="button" className="secondary" disabled={busy} onClick={() => void run(() => api.post(`${base}/start`), 'Started.')}>Start</button>
          </>
        )}
      </div>
      <div className="runner">
        {project.auto_approve
          ? <p title="A finished ticket is merged and marked done. It does not wait for review.">Auto-approve</p>
          : <p title="A finished ticket waits in review until the pull request is approved.">Review</p>}
        <button
          type="button"
          className="secondary"
          disabled={busy}
          onClick={() => void run(() => api.put(`${base}/auto-approve`, { auto_approve: !project.auto_approve }), project.auto_approve ? 'Finished tickets wait for review.' : 'Finished tickets are merged when their checks pass.')}
        >{project.auto_approve ? 'Review' : 'Auto-approve'}</button>
      </div>
      <form className="runner" onSubmit={setLimit}>
        <label htmlFor="parallel" title="How many of this project's tickets can run at once. Each one works in its own worktree. A ticket still waits until every dependency is done.">At a time
          <input id="parallel" type="number" min={1} max={8} required value={parallel} onChange={(e) => setParallel(e.target.value)} />
        </label>
        <button type="submit" className="secondary" disabled={busy}>Set</button>
      </form>
      <button type="button" className="secondary" onClick={onImport}>Import</button>
      <button type="button" className="create-btn" aria-label="Add ticket" title="Add ticket" onClick={onAdd}>
        <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 16 16" width="16" height="16" aria-hidden="true" focusable="false"><path d="M8 3v10M3 8h10" fill="none" stroke="currentColor" strokeWidth="1.75" strokeLinecap="round" /></svg>
      </button>
    </>
  )
}

/** A member's buttons: propose a ticket or an import. */
function MemberControls({ onImport, onAdd }: { onImport: () => void; onAdd: () => void }) {
  return (
    <>
      <button type="button" className="secondary" onClick={onImport} title="Propose an import. An owner approves it.">Import</button>
      <button type="button" className="create-btn" aria-label="Propose a ticket" title="Propose a ticket" onClick={onAdd}>
        <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 16 16" width="16" height="16" aria-hidden="true" focusable="false"><path d="M8 3v10M3 8h10" fill="none" stroke="currentColor" strokeWidth="1.75" strokeLinecap="round" /></svg>
      </button>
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
            <button type="submit" className="danger" disabled={busy}>Stop and return to to do</button>
          </div>
        </div>
      </form>
    </Dialog>
  )
}
