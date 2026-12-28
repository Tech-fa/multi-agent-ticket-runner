// Proposals: the owners' inbox for a project (/projects/:id/proposals) and everyone's own list (/me/proposals).
// Owners approve, edit then approve, or reject with a note. A proposer withdraws while it is pending.

import { useState, type FormEvent } from 'react'
import { useQuery } from '@tanstack/react-query'
import { Link, useParams, useSearchParams } from 'react-router-dom'
import { ApiError, api, messageOf } from '../api'
import { Avatar, Shell } from '../components/Shell'
import { useTitle } from '../hooks'
import { isLong, lineDiff } from '../lineDiff'
import { priorityChoices, priorityLabel } from '../priority'
import { age } from '../proposing'
import type { Proposal, ProjectProposals, RequirementsPage, TicketInput } from '../types'
import { useRun } from '../useRun'
import { TicketDialog } from './TicketDialog'

const FILTERS: [string, string][] = [['pending', 'Pending'], ['approved', 'Approved'], ['rejected', 'Rejected'], ['withdrawn', 'Withdrawn'], ['', 'All']]

const STATUS_LABELS: Record<string, string> = {
  pending: 'Pending',
  approved: 'Approved',
  rejected: 'Rejected',
  withdrawn: 'Withdrawn',
}

function StatusFilter({ status, base }: { status: string; base: string }) {
  return (
    <nav className="req-filters" aria-label="Filter proposals">
      {FILTERS.map(([value, label]) => (
        <Link key={label} to={value === 'pending' ? base : base + '?status=' + (value === '' ? 'all' : value)} aria-current={status === value ? 'page' : undefined}>{label}</Link>
      ))}
    </nav>
  )
}

/** ?status= : pending by default, "all" for every one. */
function useStatus(): string {
  const [params] = useSearchParams()
  const raw = params.get('status') ?? 'pending'
  return raw === 'all' ? '' : raw
}

export function ProposalsPage() {
  const projectId = Number(useParams().id)
  const status = useStatus()
  const list = useQuery({
    queryKey: ['proposals', projectId, status],
    queryFn: () => api.get<ProjectProposals>(`/api/projects/${projectId}/proposals`, { status }),
    enabled: projectId > 0,
    placeholderData: (prev) => prev,
  })
  useTitle('Proposals')
  const data = list.data

  return (
    <Shell projectId={projectId} section="proposals">
      <main className="page proposals">
        <h1>Proposals</h1>
        <p className="lede">
          {data?.can_decide === false
            ? 'Your proposals for this project. An owner approves or rejects each one.'
            : 'Changes that members and their agents asked for. Nothing on the board changes until you approve.'}
        </p>
        <StatusFilter status={status} base={`/projects/${projectId}/proposals`} />
        {list.isError && <p className="error" role="alert">{messageOf(list.error)}</p>}
        {list.isPending && <p className="hint">Loading…</p>}
        {data && data.proposals.length === 0 && <p className="hint">{status === 'pending' ? 'Nothing waits for a decision.' : 'None.'}</p>}
        {data && data.proposals.map((p) => <ProposalView key={p.id} proposal={p} canDecide={data.can_decide} />)}
      </main>
    </Shell>
  )
}

export function MyProposalsPage() {
  const status = useStatus()
  const list = useQuery({
    queryKey: ['my-proposals', status],
    queryFn: () => api.get<{ proposals: Proposal[] }>('/api/me/proposals', { status }),
    placeholderData: (prev) => prev,
  })
  useTitle('My proposals')

  return (
    <Shell section="my-proposals">
      <main className="page proposals">
        <h1>My proposals</h1>
        <p className="lede">The ticket and requirement changes you, or your agent, sent to the project owners.</p>
        <StatusFilter status={status} base="/me/proposals" />
        {list.isError && <p className="error" role="alert">{messageOf(list.error)}</p>}
        {list.isPending && <p className="hint">Loading…</p>}
        {list.data && list.data.proposals.length === 0 && <p className="hint">None.</p>}
        {list.data?.proposals.map((p) => <ProposalView key={p.id} proposal={p} canDecide={false} mine showProject />)}
      </main>
    </Shell>
  )
}

interface ViewProps {
  proposal: Proposal
  canDecide: boolean
  /** The proposer's own list: withdraw while pending. */
  mine?: boolean
  showProject?: boolean
}

function ProposalView({ proposal: p, canDecide, mine = false, showProject = false }: ViewProps) {
  const { run, busy } = useRun()
  const [rejecting, setRejecting] = useState(false)
  const [note, setNote] = useState('')
  const [editing, setEditing] = useState(false)
  const [staleError, setStaleError] = useState('')
  const pending = p.status === 'pending'
  const board = `/projects/${p.project_id}/board`
  const ticketLink = (key: string) => <Link to={`${board}#card-${encodeURIComponent(key)}`}>{key}</Link>

  async function approve() {
    setStaleError('')
    // useRun shows the error and refetches, so a proposal that went stale since this page loaded comes back
    // with its stale banner and the current state before it can be approved anyway.
    await run(async () => {
      try {
        return await api.post(`/api/proposals/${p.id}/approve`, { force: p.stale })
      } catch (e) {
        if (e instanceof ApiError && e.status === 409) {
          setStaleError(e.message)
        }
        throw e
      }
    })
  }

  async function reject(event: FormEvent) {
    event.preventDefault()
    const done = await run(() => api.post(`/api/proposals/${p.id}/reject`, { note }))
    if (done !== undefined) {
      setRejecting(false)
      setNote('')
    }
  }

  const isTicketForm = p.kind === 'ticket_create' || p.kind === 'ticket_edit'

  return (
    <article className={'panel proposal proposal-' + p.status} id={'proposal-' + p.id}>
      <header className="proposal-head">
        {p.proposer && <Avatar user={p.proposer} />}
        <span className="grow">
          <strong>{p.proposer?.login ?? 'Someone'}</strong>
          {p.via === 'agent' && <span className="chip">via agent</span>}
          {p.from_ticket !== '' && <> while on {ticketLink(p.from_ticket)}</>}
          {' · '}<span className="hint" title={p.created_at}>{age(p.created_at)}</span>
          {showProject && <> · <Link to={board}>{p.project_name}</Link></>}
        </span>
        <span className={'req-state proposal-state-' + p.status}>{STATUS_LABELS[p.status] ?? p.status}</span>
      </header>
      <h2>
        {p.kind_label}
        {p.target_key !== '' && <> {p.kind.startsWith('ticket_') ? ticketLink(p.target_key) : p.target_key}</>}
      </h2>
      {p.reason !== '' && <p className="pre-line proposal-reason">{p.reason}</p>}
      {pending && (p.stale || staleError !== '') && <StaleBanner proposal={p} />}
      {pending && p.current === null && (p.kind === 'ticket_delete' || p.kind === 'ticket_requeue') && <p className="hint">The ticket is gone.</p>}
      {p.diff.length > 0 && (
        <dl className="proposal-diff">
          {p.diff.map((d) => (
            <div key={d.field}>
              <dt>{d.label}</dt>
              <dd>{isLong(d.old) || isLong(d.new) ? <LineDiff before={d.old} after={d.new} /> : <><del>{d.old === '' ? '(empty)' : d.old}</del> → <ins>{d.new === '' ? '(empty)' : d.new}</ins></>}</dd>
            </div>
          ))}
        </dl>
      )}
      {pending && p.kind === 'ticket_edit' && p.diff.length === 0 && <p className="hint">No field differs from the ticket as it is now.</p>}
      {p.fields.length > 0 && (
        <dl className="import-summary proposal-fields">
          {p.fields.map((f) => <div key={f.field}><dt>{f.label}</dt><dd className="pre-line">{f.value}</dd></div>)}
        </dl>
      )}
      {p.kind === 'import' && <ImportBrief payload={p.payload} />}
      {pending && p.kind === 'ticket_delete' && p.current !== null && <p>Deletes {p.target_key}: {String((p.current.input as Record<string, unknown> | undefined)?.summary ?? '')}</p>}
      {p.files.length > 0 && <p className="hint">Files: {p.files.map((f) => f.filename + ' (' + Math.max(1, Math.round(f.size / 1024)) + ' KB)').join(', ')}</p>}
      {!pending && (
        <p className="proposal-decision">
          {STATUS_LABELS[p.status]}{p.decided_by && p.status !== 'withdrawn' ? ' by ' + p.decided_by.login : ''}{p.decided_at !== '' ? ' ' + age(p.decided_at) : ''}.
          {p.decision_note !== '' && <> <span className="pre-line">“{p.decision_note}”</span></>}
          {p.status === 'approved' && typeof p.result?.key === 'string' && (p.kind === 'ticket_create' || p.kind === 'design_set') && <> Added {ticketLink(p.result.key)}.</>}
          {p.status === 'approved' && typeof p.result?.id === 'string' && <> {p.result.id}.</>}
        </p>
      )}
      {pending && canDecide && (
        <div className="draft-actions">
          <button type="button" disabled={busy} onClick={() => void approve()}>{p.stale ? 'Approve anyway' : 'Approve'}</button>
          {p.editable && <button type="button" className="secondary" disabled={busy} onClick={() => setEditing(true)}>Edit then approve</button>}
          <button type="button" className="ghost" disabled={busy} onClick={() => setRejecting((r) => !r)}>Reject</button>
        </div>
      )}
      {rejecting && (
        <form className="proposal-reject" onSubmit={(e) => void reject(e)}>
          <label htmlFor={'reject-' + p.id}>Why it is rejected <span className="hint">the proposer sees this</span>
            <textarea id={'reject-' + p.id} rows={2} maxLength={2000} value={note} onChange={(e) => setNote(e.target.value)} />
          </label>
          <button type="submit" className="danger" disabled={busy}>Reject</button>
        </form>
      )}
      {pending && mine && (
        <div className="draft-actions">
          <button type="button" className="ghost" disabled={busy} onClick={() => void run(() => api.post(`/api/proposals/${p.id}/withdraw`))}>Withdraw</button>
        </div>
      )}
      {editing && isTicketForm && (
        <TicketDialog
          projectId={p.project_id}
          editKey={p.kind === 'ticket_edit' ? p.target_key : ''}
          epic=""
          bugOf=""
          mode="approve"
          proposal={p}
          onClose={() => setEditing(false)}
          onReportBug={() => undefined}
        />
      )}
      {editing && !isTicketForm && <EditThenApprove proposal={p} onDone={() => setEditing(false)} />}
    </article>
  )
}

function StaleBanner({ proposal: p }: { proposal: Proposal }) {
  const current = p.current
  let now = 'It no longer exists.'
  if (current !== null) {
    if (p.kind.startsWith('ticket_')) {
      const input = (current.input ?? {}) as Partial<TicketInput>
      now = 'Now: ' + String(current.status ?? '').replace(/_/g, ' ') + ' · “' + String(input.summary ?? '') + '”, changed ' + age(String(current.updated_at ?? '')) + '.'
      if (p.kind === 'ticket_requeue' && current.help_note) {
        now += ' Note: ' + String(current.help_note)
      }
    } else {
      now = 'Now: “' + String(current.text ?? '') + '”' + (current.kind ? ' (' + String(current.kind) + (current.priority ? ', ' + priorityLabel(String(current.priority)) : '') + ')' : '') + '.'
    }
  }
  return (
    <p className="banner" role="alert">
      Stale: the {p.kind.startsWith('ticket_') ? 'ticket' : 'requirement'} changed after this was proposed. {now} The changes below compare with the current version.
    </p>
  )
}

function LineDiff({ before, after }: { before: string; after: string }) {
  return (
    <pre className="line-diff">
      {lineDiff(before, after).map((line, i) => (
        <span key={i} className={'diff-' + line.op}>{(line.op === 'add' ? '+ ' : line.op === 'del' ? '- ' : '  ') + line.text + '\n'}</span>
      ))}
    </pre>
  )
}

function ImportBrief({ payload }: { payload: Record<string, unknown> }) {
  const s = (payload.summary ?? {}) as Record<string, unknown>
  if (s.requirements_only === true) {
    return (
      <p>
        A requirements file{s.project ? ' from ' + String(s.project) : ''}: {String(s.requirements ?? 0)} requirements. New ids are added and ids the file defines take its text; nothing else changes.
      </p>
    )
  }
  return (
    <p>
      A work items file{s.project ? ' for ' + String(s.project) : ''}: {String(s.work_items ?? 0)} work items, {String(s.epics ?? 0)} epics,
      {' '}{String(s.requirements ?? 0)} requirements. New items become to do; to do and Needs human items take the new text.
    </p>
  )
}

/** Edit then approve for a requirement or a blocked ticket's answer: the proposal's fields, then approve. */
function EditThenApprove({ proposal: p, onDone }: { proposal: Proposal; onDone: () => void }) {
  const isRequirement = p.kind === 'requirement_add' || p.kind === 'requirement_edit'
  const reqs = useQuery({
    queryKey: ['requirements', p.project_id, '', ''],
    queryFn: () => api.get<RequirementsPage>(`/api/projects/${p.project_id}/requirements`),
    enabled: isRequirement,
  })
  const initial: Record<string, string> = {}
  for (const [k, v] of Object.entries(p.payload)) {
    initial[k] = typeof v === 'string' ? v : ''
  }
  const [fields, setFields] = useState(initial)
  const { run, busy } = useRun()
  const set = (name: string) => (e: { target: { value: string } }) => setFields((f) => ({ ...f, [name]: e.target.value }))

  async function submit(event: FormEvent) {
    event.preventDefault()
    const done = await run(() => api.post(`/api/proposals/${p.id}/approve`, { payload: fields, force: p.stale }))
    if (done !== undefined) {
      onDone()
    }
  }

  const kinds = reqs.data?.kinds ?? {}
  const priorities = priorityChoices(reqs.data?.priorities ?? {})
  return (
    <form className="req-form proposal-edit" onSubmit={(e) => void submit(e)}>
      {p.kind === 'ticket_requeue' && (
        <label className="span-all">Answer for the agent
          <textarea rows={3} value={fields.answer ?? ''} onChange={set('answer')} />
        </label>
      )}
      {isRequirement && (
        <>
          <label>Type
            <select value={fields.kind ?? ''} onChange={set('kind')}>
              {fields.kind && !(fields.kind in kinds) && <option value={fields.kind}>{fields.kind}</option>}
              {Object.entries(kinds).map(([k, label]) => <option key={k} value={k}>{label}</option>)}
            </select>
          </label>
          <label>Priority
            <select value={fields.priority ?? ''} onChange={set('priority')}>
              <option value="">None</option>
              {Object.entries(priorities).map(([k, label]) => <option key={k} value={k}>{label}</option>)}
            </select>
          </label>
          {p.kind === 'requirement_add' && (
            <>
              <label>Area <input maxLength={10} value={fields.area ?? ''} onChange={set('area')} /></label>
              <label>Id <input maxLength={40} value={fields.id ?? ''} onChange={set('id')} /></label>
            </>
          )}
          <label className="span-all">Requirement
            <textarea rows={3} maxLength={2000} required value={fields.text ?? ''} onChange={set('text')} />
          </label>
          <label className="span-all">Source <input maxLength={200} value={fields.source ?? ''} onChange={set('source')} /></label>
        </>
      )}
      <div className="span-all draft-actions">
        <button type="submit" disabled={busy}>Approve</button>
        <button type="button" className="ghost" onClick={onDone}>Cancel</button>
      </div>
    </form>
  )
}
