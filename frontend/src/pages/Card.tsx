// One board card (index.php): summary, meta chips, what it waits on, the help note, actions for its status,
// and the collapsed details (spec, requirements, criteria, files, review comments, test output).

import { useRef, useState, type ReactNode } from 'react'
import { useQuery } from '@tanstack/react-query'
import { Link } from 'react-router-dom'
import { api, messageOf, seg } from '../api'
import { Avatar } from '../components/Shell'
import { age } from '../proposing'
import { Linkified } from '../components/Linkified'
import type { Card, FileInfo, HistoryEvent, JobPerson, Member, TicketRun, TicketRuns, UsageTotal } from '../types'
import { useRun } from '../useRun'


function statusText(status: string): string {
  return status.replace(/_/g, ' ')
}

const CI_LABELS: Record<string, string> = { pending: 'Awaiting CI', passed: 'CI passed', failed: 'CI failed', none: 'No CI' }

/** 182000 -> "182k" */
function tokens(n: number): string {
  if (n >= 1_000_000) {
    return (n / 1_000_000).toFixed(1).replace(/\.0$/, '') + 'M'
  }
  return n >= 1000 ? Math.round(n / 1000) + 'k' : String(n)
}

function usageTitle(u: UsageTotal): string {
  const runs = u.runs + ' run' + (u.runs === 1 ? '' : 's')
  const cost = u.cost_usd !== null ? ' · about USD ' + u.cost_usd.toFixed(2) + ' at API prices' : ''
  return u.input_tokens + ' input, ' + u.output_tokens + ' output, ' + u.cache_read_tokens + ' cache read, '
    + u.cache_write_tokens + ' cache write tokens over ' + runs + cost
}

/** trun beats every 60 s; past this the agent has probably stopped (the server takes the job back when the lease
 *  runs out, JOB_LEASE_SECONDS, 5 minutes by default). */
const STALE_BEAT_MS = 120_000

function beatIsStale(iso: string, now: number = Date.now()): boolean {
  const then = Date.parse(iso)
  return !Number.isNaN(then) && now - then > STALE_BEAT_MS
}

/** "alice is implementing · claude on mbp · heartbeat 2 minutes ago" for whoever holds the job. */
function JobLine({ who, verb }: { who: JobPerson; verb: string }) {
  const beat = who.last_heartbeat !== '' ? age(who.last_heartbeat) : ''
  const stale = beat !== '' && beatIsStale(who.last_heartbeat)
  const lease = who.lease_expires_at !== '' ? ' The job goes back to the queue when its lease ends (' + who.lease_expires_at + ').' : ''
  return (
    <p className={stale ? 'job-line stale' : 'job-line'}
       title={stale ? 'No heartbeat for over 2 minutes: the agent or its machine may have stopped.' + lease : undefined}>
      <Avatar user={who} />
      <span>
        <strong>{who.login}</strong> {verb}
        {who.agent !== '' && <> · {who.agent}{(who.model ?? '') !== '' && ' ' + who.model}</>}{who.machine !== '' && <> on {who.machine}</>}
        {beat !== '' && <> · <time dateTime={who.last_heartbeat} title={who.last_heartbeat}>heartbeat {beat}</time></>}
        {stale && <> · <strong className="stale-flag">no heartbeat</strong></>}
      </span>
    </p>
  )
}

/** Owners pick which member's agent gets this ticket first (nobody else's does). */
function AssigneePicker({ card, projectId }: { card: Card; projectId: number }) {
  const { run, busy } = useRun()
  const members = useQuery({
    queryKey: ['members', projectId],
    queryFn: () => api.get<{ members: Member[] }>(`/api/projects/${projectId}/members`),
  })
  const list = members.data?.members ?? []
  const value = card.assignee ? String(card.assignee.id) : ''
  const change = (next: string) =>
    run(() => api.put(`/api/tickets/${seg(card.key)}/assignee`, { user_id: next === '' ? null : Number(next) }))
  return (
    <label className="assignee">
      <span className="visually-hidden">Assignee of {card.key}</span>
      <select value={value} disabled={busy || !members.data} onChange={(e) => void change(e.target.value)}>
        <option value="">Anyone</option>
        {list.map((m) => <option key={m.user.id} value={m.user.id}>{m.user.login}</option>)}
        {card.assignee && !list.some((m) => m.user.id === card.assignee?.id) && (
          <option value={card.assignee.id}>{card.assignee.login}</option>
        )}
      </select>
    </label>
  )
}

function strings(value: unknown): string[] {
  return Array.isArray(value) ? value.map((v) => String(v)) : []
}

interface CardProps {
  card: Card
  projectId: number
  columnSize: number
  statusByKey: Record<string, string>
  glossary: Record<string, string>
  onEdit: (key: string) => void
  onStop: (key: string) => void
  /** Owner or admin: the edit, move, stop, answer and file controls. */
  canEdit: boolean
  /** Member: edit, delete and answer are proposed to the owners. */
  canPropose?: boolean
}

export function CardView({ card, projectId, columnSize, statusByKey, glossary, onEdit, onStop, canEdit, canPropose = false }: CardProps) {
  const { run, busy } = useRun()
  const [answer, setAnswer] = useState('')
  const [position, setPosition] = useState(String(card.position ?? 1))
  const [positionFor, setPositionFor] = useState(card.position)
  if (positionFor !== card.position) {
    // The card moved (or the board was refetched): show its new place.
    setPositionFor(card.position)
    setPosition(String(card.position ?? 1))
  }
  const fileInput = useRef<HTMLInputElement>(null)
  const board = `/projects/${projectId}/board`
  const spec = card.spec
  const ctx = spec && typeof spec.context === 'object' && spec.context !== null && !Array.isArray(spec.context) ? spec.context : null
  const inProgress = card.status === 'in_progress'
  const editable = canEdit && !inProgress
  const openable = (canEdit || canPropose) && !inProgress
  const movable = canEdit && card.movable
  const hasMore = card.description !== '' || spec !== null || card.files.length > 0 || card.pr_comments.length > 0 || card.evidence !== ''
  let moreLabel = 'Details'
  if (card.pr_comments.length > 0 && card.evidence !== '') {
    moreLabel = 'Details, comments, and test output'
  } else if (card.pr_comments.length > 0) {
    moreLabel = 'Details and comments'
  } else if (card.evidence !== '') {
    moreLabel = 'Details and test output'
  }

  const move = (direction: 'up' | 'down' | 'place', pos?: string) =>
    run(() => api.post(`/api/tickets/${seg(card.key)}/move`, pos === undefined ? { direction } : { direction, position: pos }))

  async function requeue() {
    const done = await run(() => api.post(`/api/tickets/${seg(card.key)}/requeue`, { answer }), card.key + ' is back in to do.')
    if (done !== undefined) {
      setAnswer('')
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

  const removeFile = (file: FileInfo) => run(() => api.del(`/api/files/${file.id}`), 'Removed ' + file.filename + '.')

  const listSection = (title: string, lines: string[]): ReactNode =>
    lines.length === 0 ? null : (
      <details className="spec" key={title}>
        <summary>{title} ({lines.length})</summary>
        <ul>{lines.map((line, i) => <li key={i}>{line}</li>)}</ul>
      </details>
    )

  const builds = Array.isArray(ctx?.builds_on) ? ctx.builds_on : []
  const needed = Array.isArray(ctx?.needed_by) ? ctx.needed_by : []
  const terms = strings(ctx?.terms)
  const dod = strings(spec?.definition_of_done)
  const ciLabel = card.status === 'in_review' && card.ci_state ? (CI_LABELS[card.ci_state] ?? '') : ''
  const assignable = canEdit && card.status !== 'done' && card.project_id > 0
  const hasMeta = card.epic !== '' || card.phase !== null || card.priority !== '' || card.estimate_days !== null

  return (
    <article className="card" id={'card-' + card.key}>
      {card.review_first && <span className="chip chip-priority" title="Review comments sent this ticket to the front of the queue">Review first</span>}
      {!openable
        ? <span className="summary">{card.summary}</span>
        : <a className="summary" href={'?edit=' + encodeURIComponent(card.key)} onClick={(e) => { e.preventDefault(); onEdit(card.key) }}>{card.summary}</a>}
      {hasMeta && (
        <div className="card-meta">
          {card.epic !== '' && (
            <Link
              className="epic-link"
              data-hue={card.epic_hue ?? 7}
              to={`${board}?epic=${encodeURIComponent(card.epic)}`}
              title={card.epic + (card.epic_description !== '' ? ' — ' + card.epic_description : '')}
            >{card.epic_name}</Link>
          )}
          {card.phase !== null && <span className="chip">Phase {card.phase}</span>}
          {card.priority !== '' && <span className={['must', 'should', 'could'].includes(card.priority) ? 'chip chip-' + card.priority : 'chip'}>{card.priority}</span>}
          {card.estimate_days !== null && <span className="chip">{card.estimate_label}d</span>}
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
      {(card.test_needs ?? []).length > 0 && (
        <p className="deps" title="Only an agent that can do this is given the review (trun can)">
          Review test needs {card.test_needs.join(', ')}
        </p>
      )}
      {card.bug_of !== '' && <p className="deps">Bug in <Link to={`${board}#card-${encodeURIComponent(card.bug_of)}`}>{card.bug_of}</Link></p>}
      {inProgress && card.claim && <JobLine who={card.claim} verb="is implementing" />}
      {card.status === 'in_review' && card.reviewer && <JobLine who={card.reviewer} verb="is reviewing" />}
      {card.status === 'in_review' && !card.reviewer && (card.review_wait ?? '') !== '' && <p className="review-wait">{card.review_wait}</p>}
      {(ciLabel !== '' || card.author || card.approved_by || (card.assignee && !canEdit)) && (
        <div className="card-meta">
          {ciLabel !== '' && <span className={'chip chip-ci-' + card.ci_state}>{ciLabel}</span>}
          {card.status === 'in_review' && card.approved_by && (
            <span className="chip" title="Approved; a member's trun merges it when CI is green and it is mergeable">
              {card.merging ? 'merging' : 'approved by ' + card.approved_by.login}
            </span>
          )}
          {card.author && <span className="chip" title="Whose agent opened the pull request">by {card.author.login}</span>}
          {card.assignee && !canEdit && <span className="chip" title="Assigned: this member's agent gets it first">for {card.assignee.login}</span>}
        </div>
      )}
      {card.status === 'need_help' && (card.blocked_from_label ?? '') !== '' && (
        <p className="blocked-from">Blocked from {card.blocked_from_label}</p>
      )}
      {card.help_note !== '' && (
        <div className={card.status === 'need_help' ? 'note note-blocked' : 'note'}>
          {card.status === 'need_help' && <p className="note-title">Why it is blocked</p>}
          <p className="note-text"><Linkified text={card.help_note} /></p>
        </div>
      )}
      {canEdit && inProgress && (
        <div className="requeue">
          <button type="button" className="danger" onClick={() => onStop(card.key)}>Stop and return to to do</button>
        </div>
      )}
      {canEdit && card.status === 'human_approval' && (
        <div className="requeue">
          <button type="button" disabled={busy} onClick={() => void run(() => api.post(`/api/tickets/${seg(card.key)}/human-approve`, {}))}>Approve for review</button>
        </div>
      )}
      {card.needs_human_approval && card.status !== 'human_approval' && card.status !== 'done' && (
        <p className="deps">Waits for human approval before review when the agent reports done.</p>
      )}
      {card.status === 'need_help' && (card.can_answer ?? canEdit) && (
        <form className="requeue" onSubmit={(e) => { e.preventDefault(); void requeue() }}>
          <textarea
            id={'answer-' + card.key}
            rows={3}
            placeholder="What is missing: the decision, the access, the fix. Whoever picks it up next reads it."
            aria-label="Details for whoever picks it up next"
            value={answer}
            onChange={(e) => setAnswer(e.target.value)}
          />
          <button type="submit" disabled={busy}>Add details and move to to do</button>
        </form>
      )}
      {card.status === 'need_help' && !(card.can_answer ?? canEdit) && (
        <p className="hint">Waiting for a project owner{card.blocked_for ? ' or ' + card.blocked_for.login : ''} to answer.</p>
      )}
      <div className="card-foot">
        <span className="key">
          {!openable ? card.key : <a href={'?edit=' + encodeURIComponent(card.key)} onClick={(e) => { e.preventDefault(); onEdit(card.key) }}>{card.key}</a>}
        </span>
        <span className="card-foot-end">
          {card.usage_total && card.usage_total.total_tokens > 0 && (
            <span className="meta usage" title={usageTitle(card.usage_total)}>{tokens(card.usage_total.total_tokens)} tokens</span>
          )}
          {card.has_log && <Link className="log-link" to={`/tickets/${encodeURIComponent(card.key)}/log`} title="Every job on this ticket and the agent's output">Log</Link>}
          {card.prs.length > 0 && (
            <span className="prs">
              {card.prs.map((pr, i) => pr.url !== null
                ? <a key={i} href={pr.url} title={pr.host !== '' ? pr.host : undefined} target="_blank" rel="noopener noreferrer">{pr.label}</a>
                : <span key={i}>{pr.label}</span>)}
            </span>
          )}
          <time className="meta" dateTime={card.updated_at}>{card.updated_at.slice(0, 10)}</time>
        </span>
      </div>
      {(movable || editable || assignable) && (
        <div className="card-actions">
          {assignable && <AssigneePicker card={card} projectId={projectId} />}
          {movable && (
            <>
              <div className="move">
                <button type="button" className="text" disabled={busy || !card.can_move_up} onClick={() => void move('up')}>Up</button>
                <button type="button" className="text" disabled={busy || !card.can_move_down} onClick={() => void move('down')}>Down</button>
              </div>
              <form className="move" onSubmit={(e) => { e.preventDefault(); void move('place', position) }}>
                <label className="visually-hidden" htmlFor={'pos-' + card.key}>Position of {card.key}</label>
                <input id={'pos-' + card.key} type="number" min={1} max={columnSize} required value={position} onChange={(e) => setPosition(e.target.value)} />
                <button type="submit" className="text" disabled={busy}>Move</button>
              </form>
            </>
          )}
          {editable && (
            <label className="text-button">
              <input ref={fileInput} type="file" multiple className="visually-hidden" onChange={(e) => void addFiles(e.target.files)} disabled={busy} />
              Add files
            </label>
          )}
        </div>
      )}
      {hasMore && (
        <details className="card-more">
          <summary>{moreLabel}</summary>
          {spec?.goal && <p className="why"><strong>Goal:</strong> {String(spec.goal)}</p>}
          {ctx?.why && <p className="why"><strong>Why:</strong> {String(ctx.why)}</p>}
          {ctx !== null && Object.keys(ctx).length > 0 && (
            <details className="spec">
              <summary>Where it fits</summary>
              {ctx.provides && <p><strong>Provides:</strong> {String(ctx.provides)}</p>}
              {builds.length > 0 && (
                <>
                  <p className="dod-label">Builds on</p>
                  <ul>
                    {builds.map((b, i) => {
                      const id = String(b.id ?? '')
                      const st = statusByKey[id] ?? 'missing'
                      return (
                        <li key={i}>
                          <Link to={`${board}#card-${encodeURIComponent(id)}`}>{id}</Link> {String(b.title ?? '')} <span className={'status-' + st}>({statusText(st)})</span>
                        </li>
                      )
                    })}
                  </ul>
                </>
              )}
              {needed.length > 0 && (
                <>
                  <p className="dod-label">Needed by</p>
                  <ul>
                    {needed.map((u, i) => (
                      <li key={i}><Link to={`${board}#card-${encodeURIComponent(String(u.id ?? ''))}`}>{String(u.id ?? '')}</Link> {String(u.title ?? '')}</li>
                    ))}
                  </ul>
                </>
              )}
              {terms.length > 0 && (
                <>
                  <p className="dod-label">Terms</p>
                  <ul className="terms">{terms.map((t) => <li key={t} title={glossary[t] ?? ''}>{t}</li>)}</ul>
                </>
              )}
            </details>
          )}
          {card.requirements.length > 0 && (
            <details className="spec">
              <summary>Requirements ({card.requirements.length})</summary>
              <ul>
                {card.requirements.map((r) => (
                  <li key={r.id}>
                    <Link to={`/projects/${projectId}/requirements#req-${encodeURIComponent(r.id)}`}><strong>{r.id}</strong></Link> {r.text}<br />
                    {r.proved_by.length === 0
                      ? <span className="req-gap">No criterion proves it</span>
                      : <span className="verify">Proved by {r.proved_by.join(', ')}</span>}
                  </li>
                ))}
              </ul>
            </details>
          )}
          {listSection('Decisions already made', strings(spec?.decisions))}
          {listSection('What done looks like', strings(spec?.done_looks_like))}
          {listSection('Human checks', strings(spec?.human_checks))}
          {(card.criteria.length > 0 || dod.length > 0) && (
            <details className="spec">
              <summary>Acceptance criteria ({card.criteria.length})</summary>
              <ul>
                {card.criteria.map((ac, i) => (
                  <li key={i}>
                    <strong>{String(ac.id)}</strong>
                    {ac.covers.length > 0 && <> <span className="verify">proves {ac.covers.join(', ')}</span></>} {String(ac.criterion ?? '')}<br />
                    <span className="threshold">Threshold: {String(ac.threshold ?? '')}</span> <span className="verify">· {String(ac.verification ?? '')}</span>
                  </li>
                ))}
              </ul>
              {dod.length > 0 && (
                <>
                  <p className="dod-label">Definition of done</p>
                  <ul>{dod.map((d, i) => <li key={i}>{d}</li>)}</ul>
                </>
              )}
            </details>
          )}
          {card.description !== '' && <p className="desc">{card.description}</p>}
          {card.files.length > 0 && (
            <ul className="files">
              {card.files.map((file) => (
                <li key={file.id}>
                  {file.is_image && <img src={file.url} alt={file.filename} />}
                  <div className="file-row">
                    <a href={file.url} download={file.is_image ? undefined : file.filename}>{file.filename}</a>
                    {editable && <button type="button" className="text" disabled={busy} onClick={() => void removeFile(file)}>Remove</button>}
                  </div>
                </li>
              ))}
            </ul>
          )}
          {card.pr_comments.length > 0 && (
            <>
              <p className="evidence-label">Pull request comments</p>
              <ul className="comments">
                {card.pr_comments.map((c, i) => (
                  <li key={i}>
                    <strong>{c.author}</strong> <span className="pre-line">{c.body}</span>
                    {c.url !== null && <> <a href={c.url}>on the pull request</a></>}
                  </li>
                ))}
              </ul>
            </>
          )}
          {card.evidence !== '' && (
            <>
              <p className="evidence-label">Captured test output</p>
              <pre className="evidence">{card.evidence}</pre>
            </>
          )}
        </details>
      )}
      <HistorySection ticketKey={card.key} />
    </article>
  )
}

/** Who did what to this ticket: proposals, decisions and owners' changes. Loaded when opened. */
function HistorySection({ ticketKey }: { ticketKey: string }) {
  const [open, setOpen] = useState(false)
  const history = useQuery({
    queryKey: ['history', ticketKey],
    queryFn: () => api.get<{ events: HistoryEvent[] }>(`/api/tickets/${seg(ticketKey)}/history`),
    enabled: open,
  })
  const runs = useQuery({
    queryKey: ['runs', ticketKey],
    queryFn: () => api.get<TicketRuns>(`/api/tickets/${seg(ticketKey)}/runs`),
    enabled: open,
  })
  const events = history.data?.events ?? []
  const runList = runs.data?.runs ?? []
  return (
    <details className="card-history" onToggle={(e) => setOpen((e.target as HTMLDetailsElement).open)}>
      <summary>History</summary>
      {runs.isError && <p className="error">{messageOf(runs.error)}</p>}
      {runList.length > 0 && (
        <>
          <p className="dod-label">Runs ({runList.length}{runs.data && runs.data.totals.total > 0 ? ', ' + tokens(runs.data.totals.total) + ' tokens' : ''})</p>
          <ul className="history runs">
            {runList.map((r) => <RunRow key={r.run_id} run={r} />)}
          </ul>
        </>
      )}
      {history.isPending && open && <p className="hint">Loading…</p>}
      {history.isError && <p className="error">{messageOf(history.error)}</p>}
      {history.isSuccess && runs.isSuccess && events.length === 0 && runList.length === 0 && <p className="hint">Nothing recorded yet.</p>}
      {events.length > 0 && (
        <ul className="history">
          {events.map((ev) => (
            <li key={ev.id}>
              {ev.user && <Avatar user={ev.user} />}
              <span>
                <strong>{ev.user?.login ?? 'The runner'}</strong> {ev.label.charAt(0).toLowerCase() + ev.label.slice(1)}
                {typeof ev.detail.proposal === 'number' && <> (proposal {ev.detail.proposal})</>}
                {ev.detail.via === 'agent' && <> via agent</>}
                {' '}<time className="hint" dateTime={ev.created_at} title={ev.created_at}>{age(ev.created_at)}</time>
              </span>
            </li>
          ))}
        </ul>
      )}
    </details>
  )
}

function duration(seconds: number | null): string {
  if (seconds === null) {
    return ''
  }
  if (seconds < 60) {
    return seconds + 's'
  }
  const m = Math.round(seconds / 60)
  return m < 60 ? m + ' min' : Math.floor(m / 60) + 'h ' + (m % 60) + 'm'
}

const SOURCE_NOTE: Record<TicketRun['usage']['source'], string> = {
  measured: 'measured by trun',
  self_reported: 'self-reported',
  unavailable: 'usage unavailable',
}

/** One job run: kind, who, agent and model, how long, how it ended, and its tokens. */
function RunRow({ run }: { run: TicketRun }) {
  const u = run.usage
  const what = [run.agent, run.model].filter((x) => x !== '').join(' · ')
  return (
    <li>
      <Avatar user={run.user} />
      <span>
        <strong>{run.user.login}</strong> {run.kind}
        {what !== '' && <> · {what}</>}
        {run.duration_seconds !== null && <> · {duration(run.duration_seconds)}</>}
        {run.outcome !== '' && <> · {run.outcome.replace(/_/g, ' ')}</>}
        {' · '}
        <span title={u.input_tokens + ' input, ' + u.output_tokens + ' output, ' + u.cache_read_tokens + ' cache read, '
          + u.cache_write_tokens + ' cache write (' + SOURCE_NOTE[u.source] + ')'
          + (u.cost_usd !== null ? ' · about USD ' + u.cost_usd.toFixed(2) + ' at API prices' : '')}>
          {u.source === 'unavailable' && u.total_tokens === 0 ? 'no usage' : tokens(u.total_tokens) + ' tokens'}
          {u.source === 'self_reported' && ' (self-reported)'}
        </span>
        {' '}<time className="hint" dateTime={run.started_at} title={run.started_at}>{age(run.started_at)}</time>
      </span>
    </li>
  )
}
