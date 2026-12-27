// A ticket's log: every job that ran on it (who, where, how it ended and why), then the agent's output.

import { useQuery } from '@tanstack/react-query'
import { Link, useParams } from 'react-router-dom'
import { ApiError, api, messageOf, seg } from '../api'
import { Linkified } from '../components/Linkified'
import { NeedHelp } from '../components/NeedHelp'
import { Shell } from '../components/Shell'
import { useTitle } from '../hooks'
import type { TicketLog, TicketRun } from '../types'

const KINDS: Record<string, string> = { implement: 'Implement', review: 'Review', draft: 'Draft', merge: 'Merge' }

const OUTCOMES: Record<string, string> = {
  done: 'Opened the pull request',
  need_help: 'Got stuck',
  released: 'Given back',
  expired: 'No heartbeat: lease expired',
  approved: 'Approved',
  changes_requested: 'Requested changes',
  merged: 'Merged',
  merge_failed: 'Merge failed',
}

const PREFIX: Record<string, string> = { agent: '', you: 'prompt › ', tool: '$ ', note: '# ' }

function when(stamp: string): string {
  return stamp === '' ? '' : stamp.slice(0, 16).replace('T', ' ')
}

function tokens(n: number): string {
  return n >= 1_000_000 ? (n / 1_000_000).toFixed(1) + 'M' : n >= 1000 ? Math.round(n / 1000) + 'k' : String(n)
}

function RunRow({ r }: { r: TicketRun }) {
  const outcome = r.ended_at === '' ? 'Running' : (OUTCOMES[r.outcome] ?? r.outcome.replace(/_/g, ' '))
  const where = [r.login, r.machine].filter((x) => x !== '').join(' on ')
  return (
    <li className={'log-run' + (r.outcome === 'need_help' || r.outcome === 'expired' || r.outcome === 'merge_failed' ? ' log-run-bad' : '')}>
      <p className="log-run-head">
        <strong>{KINDS[r.kind] ?? r.kind}</strong>
        <span>{where || 'unknown'}{r.agent !== '' && <> · {r.agent}{r.model !== '' && ' ' + r.model}</>}</span>
        <span className="meta">
          {when(r.started_at)}{r.ended_at !== '' && ' → ' + when(r.ended_at)}
          {r.ended_at === '' && r.last_heartbeat !== '' && ' · last heartbeat ' + when(r.last_heartbeat)}
          {r.total_tokens > 0 && ' · ' + tokens(r.total_tokens) + ' tokens'}
        </span>
        <span className="log-outcome">{outcome}</span>
      </p>
      {r.note !== '' && <p className="log-run-note"><Linkified text={r.note} /></p>}
    </li>
  )
}

export function LogPage() {
  const key = useParams().key ?? ''
  const log = useQuery({
    queryKey: ['ticket-log', key],
    queryFn: () => api.get<TicketLog>(`/api/tickets/${seg(key)}/log`),
    // A running ticket's log grows.
    refetchInterval: (q) => (q.state.data?.runs.some((r) => r.ended_at === '') ? 10_000 : false),
  })
  useTitle(key + ' log')
  const projectId = log.data?.ticket.project_id ?? 0
  const back = projectId > 0 ? `/projects/${projectId}/board#card-${encodeURIComponent(key)}` : '/'
  const missing = log.error instanceof ApiError && log.error.status === 404
  const data = log.data

  return (
    <Shell projectId={projectId} section="board">
      <main className="page">
        <Link className="back-link" to={back}>Back to board</Link>
        {missing ? <h1>No such ticket</h1> : <h1>{key} log</h1>}
        {log.isPending && <p className="hint">Loading…</p>}
        {log.isError && !missing && <p className="error" role="alert">{messageOf(log.error)}</p>}
        {data && (
          <>
            <p className="lede">{data.ticket.summary}</p>
            {data.ticket.status === 'need_help' && ((data.ticket.help_steps ?? '') !== '' || data.ticket.help_note !== '') && (
              <section className="log-section">
                <h2>Needs human</h2>
                <NeedHelp steps={data.ticket.help_steps ?? ''} note={data.ticket.help_note} />
              </section>
            )}
            {data.ticket.status !== 'need_help' && data.ticket.help_note !== '' && (
              <section className="log-section">
                <h2>Notes</h2>
                <p className="log-notes"><Linkified text={data.ticket.help_note} /></p>
              </section>
            )}
            <section className="log-section">
              <h2>Jobs</h2>
              {data.runs.length === 0
                ? <p className="hint">No agent has taken a job on this ticket yet.</p>
                : <ol className="log-runs">{data.runs.map((r) => <RunRow key={r.run_id} r={r} />)}</ol>}
            </section>
            <section className="log-section">
              <h2>Agent output</h2>
              {data.entries.length === 0 ? (
                <p className="hint">No output yet.</p>
              ) : (
                <pre className="log-output">
                  {data.entries.map((e, i) => (
                    <span key={i} className={'log-line log-' + e.role}>{(PREFIX[e.role] ?? '') + e.text + '\n'}</span>
                  ))}
                </pre>
              )}
            </section>
          </>
        )}
      </main>
    </Shell>
  )
}
