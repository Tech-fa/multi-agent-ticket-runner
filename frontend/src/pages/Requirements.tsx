// requirements.php: the catalogue with coverage, filters by state and type, add/edit/delete, and agent drafts.

import { useEffect, useState, type FormEvent } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { Link, useLocation, useParams, useSearchParams } from 'react-router-dom'
import { api, messageOf, seg } from '../api'
import { ConfirmDialog } from '../components/ConfirmDialog'
import { MoreMenu } from '../components/MoreMenu'
import { Shell } from '../components/Shell'
import { WhyField } from '../components/WhyField'
import { useTitle } from '../hooks'
import { ImportDialog } from './ImportDialog'
import { useFlash } from '../flashContext'
import { priorityChoices, priorityLabel } from '../priority'
import { SENT, withReason } from '../proposing'
import type { Draft, RequirementRow, RequirementsPage as Data } from '../types'
import { useRun } from '../useRun'

function Options({ choices, blank }: { choices: Record<string, string>; blank?: string }) {
  return (
    <>
      {blank !== undefined && <option value="">{blank}</option>}
      {Object.entries(choices).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
    </>
  )
}

export function RequirementsPage() {
  const projectId = Number(useParams().id)
  const [params] = useSearchParams()
  const state = params.get('state') ?? ''
  const kind = params.get('kind') ?? ''
  const location = useLocation()
  const page = useQuery({
    queryKey: ['requirements', projectId, state, kind],
    queryFn: () => api.get<Data>(`/api/projects/${projectId}/requirements`, { state, kind }),
    placeholderData: (prev) => prev,
    // A queued or running draft changes on its own.
    refetchInterval: (q) => (q.state.data?.drafts.some((d) => d.status === 'queued' || d.status === 'running') ? 10_000 : false),
  })
  const [picked, setPicked] = useState<Set<string>>(new Set())
  const [note, setNote] = useState('')
  const [draftWhy, setDraftWhy] = useState('')
  const [importOpen, setImportOpen] = useState(false)
  const [formOpen, setFormOpen] = useState<boolean | undefined>(undefined)
  const { run, busy } = useRun()
  const { notice, error } = useFlash()
  useTitle('Requirements')
  const data = page.data

  const hash = location.hash
  const loaded = data !== undefined
  useEffect(() => {
    if (loaded && hash.startsWith('#')) {
      document.getElementById(decodeURIComponent(hash.slice(1)))?.scrollIntoView({ block: 'center' })
    }
  }, [hash, loaded])

  const href = (s: string, k: string) => {
    const q = new URLSearchParams()
    if (s !== '') q.set('state', s)
    if (k !== '') q.set('kind', k)
    const qs = q.toString()
    return `/projects/${projectId}/requirements` + (qs === '' ? '' : '?' + qs)
  }
  const kindLabel = (k: string) => data?.kinds[k] ?? k
  const proposing = data !== undefined && !data.can_edit && data.can_propose
  const canWrite = data !== undefined && (data.can_edit || data.can_propose)
  const addOpen = formOpen ?? (data !== undefined && data.total === 0)
  const addLabel = proposing ? 'Propose a requirement' : 'Add requirement'
  const actions = data ? (
    <>
      {canWrite && <button type="button" onClick={() => setFormOpen(true)}>{addLabel}</button>}
      <MoreMenu>
        <a role="menuitem" href={`/api/projects/${projectId}/export/backlog`} download title="Requirements, epics and every work item, for another ticket-runner. Statuses are not exported.">Export backlog</a>
        <a role="menuitem" href={`/api/projects/${projectId}/export/requirements`} download>Export requirements</a>
        {canWrite && <button type="button" role="menuitem" className="text" onClick={() => setImportOpen(true)}>Import</button>}
      </MoreMenu>
    </>
  ) : undefined

  async function queueDraft(event: FormEvent) {
    event.preventDefault()
    const body = { ids: Array.from(picked), note }
    const result = proposing
      ? await run(() => api.post(`/api/projects/${projectId}/drafts`, withReason(body, draftWhy)), SENT)
      : await run(() => api.post(`/api/projects/${projectId}/drafts`, body))
    if (result !== undefined) {
      setPicked(new Set())
      setNote('')
      setDraftWhy('')
    }
  }

  function toggle(rid: string, on: boolean) {
    setPicked((prev) => {
      const next = new Set(prev)
      if (on) {
        next.add(rid)
      } else {
        next.delete(rid)
      }
      return next
    })
  }

  return (
    <Shell projectId={projectId} section="requirements" ownFlash actions={actions}>
      <main className="requirements">
        <h1>Requirements</h1>
        {notice !== '' && <p className="notice" role="status">{notice}</p>}
        {error !== '' && <p className="error" role="alert">{error}</p>}
        {page.isError && <p className="error" role="alert">{messageOf(page.error)}</p>}
        {page.isPending && <p className="hint">Loading…</p>}
        {data && (
          <>
            <p className="lede">Every requirement of the project, the tickets that deliver it and the acceptance criteria that prove it. A requirement is done when every ticket that delivers it is done. Tick requirements and ask the agent to draft tickets for them; you accept or discard what it proposes.</p>
            {canWrite && importOpen && <ImportDialog projectId={projectId} propose={proposing} onClose={() => setImportOpen(false)} />}
            {canWrite && <AddRequirement key={data.total} projectId={projectId} data={data} open={addOpen} onOpenChange={setFormOpen} propose={proposing} />}
            {data.drafts.length > 0 && (
              <section className="drafts" aria-labelledby="drafts-title">
                <h2 id="drafts-title">Agent drafts</h2>
                {data.stopped_with_open_drafts && <p className="error">This project has no GitHub repository, and the server's runner is stopped, so queued drafts wait.</p>}
                {data.drafts.map((d) => <DraftView key={d.id} projectId={projectId} draft={d} canEdit={data.can_edit} />)}
              </section>
            )}
            {data.total === 0 ? (
              <p className="lede">{canWrite ? <>No requirements yet. Use {addLabel}, or import a work items file with a <code>requirements</code> list from More.</> : 'No requirements yet.'}</p>
            ) : (
              <>
                <nav className="req-filters" aria-label="Filter requirements">
                  <Link to={href('', kind)} aria-current={state === '' ? 'page' : undefined}>All <span className="count">{data.total}</span></Link>
                  {Object.entries(data.states).map(([key, label]) => (
                    <Link key={key} to={href(key, kind)} aria-current={state === key ? 'page' : undefined}>{label} <span className="count">{data.counts[key] ?? 0}</span></Link>
                  ))}
                  <Link to={href('unproved', kind)} aria-current={state === 'unproved' ? 'page' : undefined} title="A ticket delivers it, but no acceptance criterion proves it">
                    No criterion proves it <span className="count">{data.unproved}</span>
                  </Link>
                </nav>
                {data.kinds_present.length > 1 && (
                  <nav className="req-filters" aria-label="Filter by type">
                    <Link to={href(state, '')} aria-current={kind === '' ? 'page' : undefined}>Every type</Link>
                    {data.kinds_present.map((k) => (
                      <Link key={k} to={href(state, k)} aria-current={kind === k ? 'page' : undefined}>{kindLabel(k)}</Link>
                    ))}
                  </nav>
                )}
                {canWrite && <form id="draft-form" className="draft-form" onSubmit={(e) => void queueDraft(e)}>
                  <label>Note for the agent <span className="hint">optional: grouping, priorities, what to avoid</span>
                    <textarea rows={2} maxLength={4000} value={note} onChange={(e) => setNote(e.target.value)} />
                  </label>
                  {proposing && <WhyField id="draft-why" value={draftWhy} onChange={setDraftWhy} />}
                  <button type="submit" disabled={busy || !data.has_directory || picked.size === 0} title={data.has_directory ? undefined : 'Link the project to a GitHub repository first'}>
                    {proposing ? 'Propose a draft' : 'Draft tickets'} for the ticked requirements{picked.size > 0 ? ' (' + picked.size + ')' : ''}
                  </button>
                  <span className="hint">{proposing
                    ? 'An owner approves queuing the draft. The agent then links the requirements to existing tickets or drafts new ones.'
                    : 'The agent links them to existing tickets or drafts new ones. Nothing reaches the board until you accept.'}</span>
                </form>}
                <table className="req-table">
                  <thead>
                    <tr>
                      <th scope="col"><span className="visually-hidden">Pick</span></th>
                      <th scope="col">Requirement</th>
                      <th scope="col">Text</th>
                      <th scope="col">Tickets and the criteria that prove it</th>
                      <th scope="col">State</th>
                    </tr>
                  </thead>
                  <tbody>
                    {data.rows.length === 0 && <tr><td colSpan={5} className="empty">Nothing matches.</td></tr>}
                    {data.rows.map((row) => (
                      <RequirementLine
                        key={row.id}
                        projectId={projectId}
                        row={row}
                        data={data}
                        picked={picked.has(row.id)}
                        onPick={(on) => toggle(row.id, on)}
                        canEdit={canWrite}
                        propose={proposing}
                      />
                    ))}
                  </tbody>
                </table>
              </>
            )}
          </>
        )}
      </main>
    </Shell>
  )
}

function AddRequirement({ projectId, data, open, onOpenChange, propose }: {
  projectId: number
  data: Data
  open: boolean
  onOpenChange: (open: boolean) => void
  propose: boolean
}) {
  const [fields, setFields] = useState({ kind: 'functional', priority: '', area: '', id: '', text: '', source: '' })
  const [why, setWhy] = useState('')
  const { run, busy } = useRun()
  const set = (name: keyof typeof fields) => (e: { target: { value: string } }) => setFields((f) => ({ ...f, [name]: e.target.value }))
  const priorities = priorityChoices(data.priorities)
  const moreFilled = [fields.area, fields.id, fields.source].filter((v) => v.trim() !== '').length

  async function submit(event: FormEvent) {
    event.preventDefault()
    const result = propose
      ? await run(() => api.post(`/api/projects/${projectId}/requirements`, withReason(fields, why)), SENT)
      : await run(() => api.post(`/api/projects/${projectId}/requirements`, fields))
    if (result !== undefined) {
      setFields((f) => ({ ...f, id: '', text: '', source: '' }))
      setWhy('')
    }
  }

  return (
    <details className="req-add" id="req-add" open={open} onToggle={(e) => onOpenChange((e.currentTarget as HTMLDetailsElement).open)}>
      <summary>{propose ? 'Propose a requirement' : 'Add a requirement'}</summary>
      <form className="req-form" onSubmit={(e) => void submit(e)}>
        <label>Type
          <select required value={fields.kind} onChange={set('kind')}><Options choices={data.kinds} /></select>
        </label>
        <label>Priority
          <select value={fields.priority} onChange={set('priority')}><Options choices={priorities} blank="None" /></select>
        </label>
        <label className="span-all">Requirement
          <textarea rows={3} maxLength={2000} required placeholder="The platform shall ..." value={fields.text} onChange={set('text')} />
        </label>
        <details className="span-all editor-more">
          <summary>{moreFilled > 0 ? 'More options (' + moreFilled + ' filled in)' : 'More options'}</summary>
          <div className="req-form">
            <label>Area <span className="hint">optional, like RSK</span>
              <input maxLength={10} placeholder="RSK" value={fields.area} onChange={set('area')} />
            </label>
            <label>Id <span className="hint">empty = next free, like FR-RSK-12</span>
              <input maxLength={40} placeholder="FR-RSK-12" value={fields.id} onChange={set('id')} />
            </label>
            <label className="span-all">Source <span className="hint">optional: document, section, person</span>
              <input maxLength={200} value={fields.source} onChange={set('source')} />
            </label>
          </div>
        </details>
        {propose && <div className="span-all"><WhyField id="req-add-why" value={why} onChange={setWhy} /></div>}
        <div className="span-all"><button type="submit" disabled={busy}>{propose ? 'Propose' : 'Add requirement'}</button></div>
      </form>
    </details>
  )
}

interface LineProps {
  projectId: number
  row: RequirementRow
  data: Data
  picked: boolean
  onPick: (on: boolean) => void
  canEdit: boolean
  /** A member: the edit and the delete are proposed. */
  propose: boolean
}

function RequirementLine({ projectId, row, data, picked, onPick, canEdit, propose }: LineProps) {
  const req = row.requirement
  const [fields, setFields] = useState({ kind: req.kind ?? '', priority: req.priority ?? '', text: req.text ?? '', source: req.source ?? '' })
  const [why, setWhy] = useState('')
  const [confirmDelete, setConfirmDelete] = useState(false)
  const { run, busy } = useRun()
  const flash = useFlash()
  const client = useQueryClient()
  const path = `/api/projects/${projectId}/requirements/${seg(row.id)}`
  const save = () => (propose ? run(() => api.put(path, withReason(fields, why)), SENT) : run(() => api.put(path, fields)))
  const remove = async () => {
    if (propose) {
      await api.del(path, { reason: why.trim() })
      flash.showNotice(SENT)
    } else {
      const result = await api.del<{ notice: string }>(path)
      flash.showNotice(result.notice)
    }
    await client.invalidateQueries()
  }
  const set = (name: keyof typeof fields) => (e: { target: { value: string } }) => setFields((f) => ({ ...f, [name]: e.target.value }))
  const board = `/projects/${projectId}/board`
  const kindChoices = fields.kind !== '' && !(fields.kind in data.kinds) ? { ...data.kinds, [fields.kind]: fields.kind } : data.kinds
  const priorities = priorityChoices(data.priorities)

  return (
    <tr id={'req-' + row.id}>
      <td>{canEdit && row.in_catalogue && <input type="checkbox" form="draft-form" aria-label={'Pick ' + row.id} checked={picked} onChange={(e) => onPick(e.target.checked)} />}</td>
      <th scope="row">
        {row.id}
        {req.kind && <><br /><span className="chip">{data.kinds[req.kind] ?? req.kind}</span></>}
        {req.priority && <><br /><span className={'chip chip-' + req.priority}>{priorityLabel(req.priority)}</span></>}
        {row.in_draft && <><br /><span className="chip chip-priority">in a draft</span></>}
      </th>
      <td>
        {req.text}
        {req.source && <><br /><span className="hint">{req.source}</span></>}
        {canEdit && row.in_catalogue && (
          <details className="req-edit">
            <summary>Edit</summary>
            <form
              className="req-form"
              onSubmit={(e) => { e.preventDefault(); void save() }}
            >
              <label>Type <select value={fields.kind} onChange={set('kind')}><Options choices={kindChoices} /></select></label>
              <label>Priority <select value={fields.priority} onChange={set('priority')}><Options choices={priorities} blank="None" /></select></label>
              <label className="span-all">Requirement <textarea rows={3} maxLength={2000} required value={fields.text} onChange={set('text')} /></label>
              <label className="span-all">Source <input maxLength={200} value={fields.source} onChange={set('source')} /></label>
              {propose && <div className="span-all"><WhyField id={'req-why-' + row.id} value={why} onChange={setWhy} /></div>}
              <div className="span-all"><button type="submit" disabled={busy}>{propose ? 'Propose' : 'Save'}</button></div>
            </form>
            {row.can_delete && (
              <p className="req-delete">
                <button type="button" className="danger" disabled={busy} onClick={() => setConfirmDelete(true)}>{propose ? 'Propose deleting ' + row.id : 'Delete ' + row.id}</button>
              </p>
            )}
            {confirmDelete && (
              <ConfirmDialog
                title={propose ? `Propose deleting ${row.id}?` : `Delete ${row.id}?`}
                confirmLabel={propose ? 'Propose deleting ' + row.id : 'Delete ' + row.id}
                onClose={() => setConfirmDelete(false)}
                onConfirm={remove}
              >
                {propose ? (
                  <p>The owners will be asked to delete <strong>{row.id}</strong>. Nothing changes until they approve.</p>
                ) : (
                  <p><strong>{row.id}</strong> will be deleted from the catalogue.</p>
                )}
              </ConfirmDialog>
            )}
          </details>
        )}
      </td>
      <td>
        {row.tickets.length === 0 && <span className="req-gap">No ticket delivers it</span>}
        <ul className="req-tickets">
          {row.tickets.map((t) => (
            <li key={t.key}>
              <Link to={`${board}#card-${encodeURIComponent(t.key)}`}>{t.key}</Link>{' '}
              <span className={'status-' + t.status}>({t.status.replace(/_/g, ' ')})</span>{' '}
              {t.criteria.length === 0 ? <span className="req-gap">no criterion</span> : t.criteria.join(', ')}
            </li>
          ))}
        </ul>
      </td>
      <td><span className={'req-state req-state-' + row.state}>{row.state_label}</span></td>
    </tr>
  )
}

function DraftView({ projectId, draft, canEdit }: { projectId: number; draft: Draft; canEdit: boolean }) {
  const { run, busy } = useRun()
  const board = `/projects/${projectId}/board`
  const base = `/api/projects/${projectId}/drafts/${draft.id}`
  const plan = draft.plan
  const lines = (text: string | undefined) => (text ?? '').split('\n').filter((l) => l.trim() !== '')

  return (
    <article className={'draft draft-' + draft.status} id={'draft-' + draft.id}>
      <header>
        <strong>Draft {draft.id}</strong>
        <span className={'req-state draft-state-' + draft.status}>{draft.status_label}</span>
        <span className="draft-reqs">{draft.requirement_ids.join(', ')}</span>
        <span className="hint">{draft.created_at.slice(0, 16)}</span>
      </header>
      {draft.note.trim() !== '' && <p className="draft-note pre-line">{draft.note}</p>}
      {draft.status === 'queued' && <p className="hint">Waiting for the runner.</p>}
      {draft.status === 'running' && <p className="hint">The agent is reading the project (read-only). This page checks again every 10 seconds.</p>}
      {draft.status === 'failed' && <p className="error">{draft.error}</p>}
      {draft.status === 'accepted' && draft.created_keys.length > 0 && (
        <p>Tickets: {draft.created_keys.map((k) => <span key={k}><Link to={`${board}#card-${encodeURIComponent(k)}`}>{k}</Link> </span>)}</p>
      )}
      {plan !== null && (
        <>
          {plan.summary && <p>{plan.summary}</p>}
          {(plan.links ?? []).map((link, i) => (
            <div className="draft-item" key={'l' + i}>
              <p><strong>Link to <Link to={`${board}#card-${encodeURIComponent(String(link.ticket))}`}>{String(link.ticket)}</Link></strong>: adds {(Array.isArray(link.requirements) ? link.requirements : []).join(', ')}</p>
              {link.reason && <p className="hint">{link.reason}</p>}
            </div>
          ))}
          {(plan.tickets ?? []).map((t, i) => (
            <details className="draft-item spec" key={'t' + i}>
              <summary>
                New ticket: {String(t.summary ?? '')}
                {t.priority && <> <span className={'chip chip-' + t.priority}>{priorityLabel(t.priority)}</span></>}
                {t.epic && <> <span className="chip">{t.epic}</span></>}
                {t.estimate !== undefined && t.estimate !== '' && <> <span className="chip">{String(t.estimate)} d</span></>}
              </summary>
              <p className="pre-line">{String(t.description ?? '')}</p>
              <p>
                <strong>Requirements:</strong> {String(t.requirements ?? '').split('\n').join(', ')}
                {Array.isArray(t.depends_on) && t.depends_on.length > 0 && <> · <strong>Depends on:</strong> {t.depends_on.join(', ')}</>}
              </p>
              {lines(t.scope_in).length > 0 && <><p><strong>In scope</strong></p><ul>{lines(t.scope_in).map((l, j) => <li key={j}>{l}</li>)}</ul></>}
              {lines(t.scope_out).length > 0 && <><p><strong>Out of scope</strong></p><ul>{lines(t.scope_out).map((l, j) => <li key={j}>{l}</li>)}</ul></>}
              <p><strong>Acceptance criteria</strong></p>
              <ul>
                {(t.criteria ?? []).map((ac, j) => (
                  <li key={j}>
                    <strong>{String(ac.id ?? '')}</strong> {String(ac.criterion ?? '')}{' '}
                    <span className="hint">({String(ac.verification ?? '')}; {String(ac.threshold ?? '')}{ac.covers ? '; proves ' + ac.covers : ''})</span>
                  </li>
                ))}
              </ul>
            </details>
          ))}
        </>
      )}
      {canEdit && (draft.can_accept || draft.can_retry || draft.can_discard) && (
        <div className="draft-actions">
          {draft.can_accept && <button type="button" disabled={busy} onClick={() => void run(() => api.post(`${base}/accept`))}>Accept: add to the board</button>}
          {draft.can_retry && <button type="button" className="secondary" disabled={busy} onClick={() => void run(() => api.post(`${base}/retry`))}>Retry</button>}
          {draft.can_discard && <button type="button" className="ghost" disabled={busy} onClick={() => void run(() => api.post(`${base}/discard`))}>Discard</button>}
        </div>
      )}
    </article>
  )
}
