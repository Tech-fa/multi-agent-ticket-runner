// The ticket opened from a board card: details, history, files, review comments and test output.
// Owners can edit from here; in-progress tickets and members who cannot edit see it read-only.

import { useState, type ReactNode } from 'react'
import { useQuery } from '@tanstack/react-query'
import { Link } from 'react-router-dom'
import { api, messageOf, seg } from '../api'
import { Avatar } from '../components/Shell'
import { Dialog } from '../components/Dialog'
import { Linkified } from '../components/Linkified'
import { HelpReady } from '../components/HelpReady'
import { HumanNeedActions, HumanNeedSummary } from '../components/HumanNeed'
import { NeedHelp } from '../components/NeedHelp'
import { suggestedReply } from '../helpSteps'
import { compactTokens, notMeasured, tokenTotal } from '../numbers'
import { statusLabel } from '../statusLabel'
import { age, fullWhen } from '../proposing'
import { priorityLabel } from '../priority'
import type { Card, FileInfo, HistoryEvent, TicketDetail, TicketRun, TicketRuns, UsageTotal } from '../types'
import { useRun } from '../useRun'
import { JobLine } from './JobLine'

function statusText(status: string): string {
  return statusLabel(status)
}

const CI_LABELS: Record<string, string> = { pending: 'Awaiting CI', passed: 'CI passed', failed: 'CI failed', none: 'No CI' }

function usageTitle(u: UsageTotal): string {
  const runs = u.runs + ' run' + (u.runs === 1 ? '' : 's')
  const cost = u.cost_usd !== null ? ' · about USD ' + u.cost_usd.toFixed(2) + ' at API prices' : ''
  return u.input_tokens + ' input, ' + u.output_tokens + ' output, ' + u.cache_read_tokens + ' cache read, '
    + u.cache_write_tokens + ' cache write tokens over ' + runs + cost
}

function strings(value: unknown): string[] {
  return Array.isArray(value) ? value.map((v) => String(v)) : []
}

interface TicketViewProps {
  ticketKey: string
  projectId: number
  statusByKey: Record<string, string>
  glossary: Record<string, string>
  canEdit: boolean
  canPropose: boolean
  onClose: () => void
  onEdit: (key: string) => void
  onStop: (key: string) => void
  onReportBug: (key: string) => void
}

export function TicketView({ ticketKey, projectId, statusByKey, glossary, canEdit, canPropose, onClose, onEdit, onStop, onReportBug }: TicketViewProps) {
  const detail = useQuery({
    queryKey: ['ticket', ticketKey],
    queryFn: () => api.get<TicketDetail>(`/api/tickets/${seg(ticketKey)}`),
  })
  const card = detail.data?.ticket
  const title = card ? card.key : ticketKey
  const inProgress = card?.status === 'in_progress'
  const canChange = Boolean(card) && (canEdit || canPropose) && !inProgress

  return (
    <Dialog title={title} onClose={onClose} wide className="modal-ticket">
      <div className="modal-body ticket-view">
        {detail.isPending && <p className="hint">Loading…</p>}
        {detail.isError && <p className="error" role="alert">{messageOf(detail.error)}</p>}
        {card && (
          <TicketBody
            card={card}
            projectId={projectId}
            statusByKey={statusByKey}
            glossary={glossary}
            canEdit={canEdit}
          />
        )}
      </div>
      {card && (canChange || (canEdit && inProgress)) && (
        <div className="modal-ticket-foot">
          {canChange && (
            <button type="button" onClick={() => onEdit(card.key)}>{canEdit ? 'Edit' : 'Propose changes'}</button>
          )}
          {canChange && (
            <button type="button" className="secondary" onClick={() => onReportBug(card.key)}>Report a bug in this ticket</button>
          )}
          {canEdit && inProgress && (
            <button type="button" className="danger" onClick={() => onStop(card.key)}>Stop and send back to To do</button>
          )}
        </div>
      )}
    </Dialog>
  )
}

function TicketBody({ card, projectId, statusByKey, glossary, canEdit }: {
  card: Card
  projectId: number
  statusByKey: Record<string, string>
  glossary: Record<string, string>
  canEdit: boolean
}) {
  const { run, busy } = useRun()
  const board = `/projects/${projectId}/board`
  const spec = card.spec
  const ctx = spec && typeof spec.context === 'object' && spec.context !== null && !Array.isArray(spec.context) ? spec.context : null
  const inProgress = card.status === 'in_progress'
  const editable = canEdit && !inProgress
  const builds = Array.isArray(ctx?.builds_on) ? ctx.builds_on : []
  const needed = Array.isArray(ctx?.needed_by) ? ctx.needed_by : []
  const terms = strings(ctx?.terms)
  const dod = strings(spec?.definition_of_done)
  const ciLabel = card.status === 'in_review' && card.ci_state ? (CI_LABELS[card.ci_state] ?? '') : ''

  const listSection = (title: string, lines: string[]): ReactNode =>
    lines.length === 0 ? null : (
      <details className="spec" key={title}>
        <summary>{title} ({lines.length})</summary>
        <ul>{lines.map((line, i) => <li key={i}>{line}</li>)}</ul>
      </details>
    )

  const removeFile = (file: FileInfo) => run(() => api.del(`/api/files/${file.id}`), 'Removed ' + file.filename + '.')

  return (
    <>
      <p className="issue-summary">{card.summary}</p>
      <div className="card-meta">
        <span className="chip">{card.human_need ? 'Needs human' : statusText(card.status)}</span>
        {card.review_first && <span className="chip chip-priority" title="Review comments sent this ticket to the front of the queue">Review first</span>}
        {card.epic !== '' && (
          <Link
            className="epic-link"
            data-hue={card.epic_hue ?? 7}
            to={`${board}?epic=${encodeURIComponent(card.epic)}`}
            title={card.epic + (card.epic_description !== '' ? ' — ' + card.epic_description : '')}
          >{card.epic_name}</Link>
        )}
        {card.phase !== null && <span className="chip">Phase {card.phase}</span>}
        {card.priority !== '' && <span className={['must', 'should', 'could'].includes(card.priority) ? 'chip chip-' + card.priority : 'chip'}>{priorityLabel(card.priority)}</span>}
        {card.estimate_days !== null && <span className="chip">{card.estimate_label}d</span>}
        {ciLabel !== '' && <span className={'chip chip-ci-' + card.ci_state}>{ciLabel}</span>}
        {card.status === 'in_review' && card.approved_by && (
          <span className="chip" title="Approved; a member's trun merges it when CI is green and it is mergeable">
            {card.merging ? 'merging' : 'approved by ' + card.approved_by.login}
          </span>
        )}
        {card.author && <span className="chip" title="Whose agent opened the pull request">by {card.author.login}</span>}
        {card.assignee && <span className="chip" title="Assigned: this member's agent gets it first">for {card.assignee.login}</span>}
      </div>
      <p className="hint">
        Updated <time dateTime={card.updated_at} title={fullWhen(card.updated_at)}>{age(card.updated_at)}</time>
        {card.created_at !== '' && <> · created <time dateTime={card.created_at} title={fullWhen(card.created_at)}>{age(card.created_at)}</time></>}
        {card.usage_total && card.usage_total.total_tokens > 0 && (
          <> · <span className="usage" title={usageTitle(card.usage_total)}>{compactTokens(card.usage_total.total_tokens)} tokens</span></>
        )}
        {card.has_log && <> · <Link className="log-link" to={`/tickets/${encodeURIComponent(card.key)}/log`}>Log</Link></>}
      </p>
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
      {card.status === 'in_review' && !card.human_need && !card.reviewer && (card.review_wait ?? '') !== '' && <p className="review-wait">{card.review_wait}</p>}
      {card.human_need && <HumanNeedSummary need={card.human_need} showWho />}
      {(card.owner_wait_note ?? '') !== '' && <p className="review-wait">{card.owner_wait_note}</p>}
      {card.status === 'need_help' && ((card.help_steps ?? '') !== '' || card.help_note !== '') && (
        <NeedHelp steps={card.help_steps ?? ''} note={card.help_note} />
      )}
      {card.status === 'need_help' && card.help_ready && (
        <HelpReady ready={card.help_ready} />
      )}
      <HumanNeedActions card={card} canEdit={canEdit} />
      {card.human_need?.kind === 'fix_problem' && (card.can_answer ?? canEdit) && (
        <NeedHelpAnswer card={card} />
      )}
      {card.status !== 'need_help' && card.help_note !== '' && (
        <div className="note">
          <p className="note-text"><Linkified text={card.help_note} /></p>
        </div>
      )}
      {card.needs_human_approval && card.status !== 'human_approval' && card.status !== 'done' && (
        <p className="deps">Waits for human approval before review when the agent reports done.</p>
      )}
      {card.prs.length > 0 && (
        <p className="prs">
          {card.prs.map((pr, i) => pr.url !== null
            ? <a key={i} href={pr.url} title={pr.host !== '' ? pr.host : undefined} target="_blank" rel="noopener noreferrer">{pr.label}</a>
            : <span key={i}>{pr.label}</span>)}
        </p>
      )}
      {inProgress && <p className="hint">{card.key} is in progress. It cannot be edited, reordered, or deleted until it finishes or needs human.</p>}
      {spec?.goal && <p className="why"><strong>Goal:</strong> {String(spec.goal)}</p>}
      {ctx?.why && <p className="why"><strong>Why:</strong> {String(ctx.why)}</p>}
      {ctx !== null && Object.keys(ctx).length > 0 && (
        <details className="spec" open>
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
      {card.description !== '' && (
        <>
          <p className="dod-label">Details</p>
          <p className="desc">{card.description}</p>
        </>
      )}
      {card.files.length > 0 && (
        <>
          <p className="dod-label">Files</p>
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
        </>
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
      <HistorySection ticketKey={card.key} />
    </>
  )
}

/** Who did what to this ticket: proposals, decisions and owners' changes. Loaded when opened. */
function HistorySection({ ticketKey }: { ticketKey: string }) {
  const [open, setOpen] = useState(true)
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
    <details className="card-history" open={open} onToggle={(e) => setOpen((e.target as HTMLDetailsElement).open)}>
      <summary>History</summary>
      {runs.isError && <p className="error">{messageOf(runs.error)}</p>}
      {runList.length > 0 && (
        <>
          <p className="dod-label">Runs ({runList.length}{runs.data ? runsTokens(runs.data.totals) : ''})</p>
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
                {ev.kind === 'ignored_comment'
                  ? ev.label
                  : <><strong>{ev.user?.login ?? 'The runner'}</strong> {ev.label.charAt(0).toLowerCase() + ev.label.slice(1)}</>}
                {typeof ev.detail.proposal === 'number' && <> (proposal {ev.detail.proposal})</>}
                {ev.detail.via === 'agent' && <> via agent</>}
                {' '}<time className="hint" dateTime={ev.created_at} title={fullWhen(ev.created_at)}>{age(ev.created_at)}</time>
              </span>
            </li>
          ))}
        </ul>
      )}
    </details>
  )
}

function NeedHelpAnswer({ card }: { card: Card }) {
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

  async function requeue() {
    const done = await run(() => api.post(`/api/tickets/${seg(card.key)}/requeue`, { answer }), card.key + ' is back in to do.')
    if (done !== undefined) {
      setDraft('')
    }
  }

  return (
    <form className="requeue" onSubmit={(e) => { e.preventDefault(); void requeue() }}>
      <textarea
        id={'ticket-answer-' + card.key}
        rows={3}
        placeholder="What is missing: the decision, the access, the fix. Whoever picks it up next reads it."
        aria-label="Details for whoever picks it up next"
        value={answer}
        onChange={(e) => setDraft(e.target.value)}
      />
      <button type="submit" disabled={busy}>Move to to-do</button>
    </form>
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
  unavailable: 'not measured',
}

/** The tokens of all the runs, for the heading: ", 1.5k tokens", ", 1.5k tokens (1 not measured)" or ", not measured". */
function runsTokens(totals: TicketRuns['totals']): string {
  if (notMeasured(totals)) {
    return ', not measured'
  }
  return totals.total > 0 ? ', ' + tokenTotal(totals, (n) => compactTokens(n) + ' tokens') : ''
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
          {u.source === 'unavailable' && run.kind !== 'merge' ? 'Not measured' : compactTokens(u.total_tokens) + ' tokens'}
          {u.source === 'self_reported' && ' (self-reported)'}
        </span>
        {' '}<time className="hint" dateTime={run.started_at} title={fullWhen(run.started_at)}>{age(run.started_at)}</time>
      </span>
    </li>
  )
}
