// Project settings: the tickets and tokens of each agent in this project, over all time. The server decides whose
// agents a person sees (owners and the admin everyone's, members their own).

import { useQuery } from '@tanstack/react-query'
import { Link } from 'react-router-dom'
import { api, messageOf } from '../api'
import { compactTokens, full, notMeasured, tokenTotal, unmeasuredJobs } from '../numbers'
import type { AgentContribution, Contributions } from '../types'
import { Avatar } from './Shell'
import { Tile } from './Tile'

export function ContributionsCard({ projectId }: { projectId: number }) {
  const contributions = useQuery({
    queryKey: ['contributions', projectId],
    queryFn: () => api.get<Contributions>(`/api/projects/${projectId}/contributions`),
  })
  return (
    <section className="editor" aria-labelledby="contributions-title" id="contributions">
      <h2 id="contributions-title">Contributions</h2>
      {contributions.isPending && <p className="hint">Loading…</p>}
      {contributions.isError && <p className="error" role="alert">{messageOf(contributions.error)}</p>}
      {contributions.data && <ContributionsView data={contributions.data} />}
    </section>
  )
}

export function ContributionsView({ data }: { data: Contributions }) {
  const { agents, totals } = data
  if (totals.runs === 0) {
    return <p className="hint">No agent has worked on this project yet. <Link to="/connect">Connect an agent</Link> to start.</p>
  }
  return (
    <>
      <p className="hint">
        What each agent did in this project so far.
        {data.scope === 'member' && ' The totals are everyone’s; the table shows only your own agents.'}
      </p>
      <div className="stat-tiles">
        <Tile label="Tickets done" value={full(totals.tickets_done)} />
        <Tile label="Tickets reviewed" value={full(totals.tickets_reviewed)} />
        <Tile
          label="Tokens"
          value={notMeasured(totals) ? 'Not measured' : compactTokens(totals.total)}
          title={tokenTotal(totals, full)}
          note={totals.unmeasured_runs > 0 ? unmeasuredJobs(totals.unmeasured_runs) : undefined}
        />
      </div>
      {agents.length === 0
        ? <p className="hint">Your agents have not worked on this project yet.</p>
        : <AgentTable agents={agents} projectTokens={totals.total} />}
      {totals.unmeasured_runs > 0 && (
        <p className="hint">
          {unmeasuredJobs(totals.unmeasured_runs)}. Tokens that were not measured are missing from the total, so the shares are not exact.
        </p>
      )}
      <p className="hint">
        A ticket counts as done for every agent that handed in a pull request for it, and once in the total. Tokens
        include cache reads and writes, and cover every job: implement, review, draft and merge.
      </p>
    </>
  )
}

function AgentTable({ agents, projectTokens }: { agents: AgentContribution[]; projectTokens: number }) {
  return (
    <div className="table-scroll">
      <table className="usage-table">
        <caption className="visually-hidden">Tickets and tokens per agent</caption>
        <thead>
          <tr>
            <th scope="col">Agent</th>
            <th scope="col" className="num">Tickets done</th>
            <th scope="col" className="num">Reviewed</th>
            <th scope="col" className="num">Jobs</th>
            <th scope="col" className="num">Tokens</th>
            <th scope="col">Share of tokens</th>
            <th scope="col">Last job</th>
          </tr>
        </thead>
        <tbody>
          {agents.map((a) => (
            <tr key={a.user.id + ' ' + a.agent}>
              <th scope="row">
                <span className="who-cell"><Avatar user={a.user} />{a.user.login} · {a.agent || 'unknown agent'}</span>
              </th>
              <td className="num"><strong>{full(a.tickets_done)}</strong></td>
              <td className="num">{full(a.tickets_reviewed)}</td>
              <td className="num">{full(a.runs)}</td>
              <td className="num" title={tokenTotal(a, full)}>{tokenTotal(a)}</td>
              <td>{notMeasured(a) ? '—' : <ShareBar share={projectTokens > 0 ? a.total / projectTokens : 0} />}</td>
              <td><time dateTime={a.last_run_at}>{a.last_run_at.slice(0, 10)}</time></td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}

/** The agent's part of the project's tokens, as an SVG bar (no inline styles: the CSP) and a percentage. */
function ShareBar({ share }: { share: number }) {
  const percent = share * 100
  return (
    <span className="share-cell">
      <svg className="share-bar" viewBox="0 0 100 6" preserveAspectRatio="none" aria-hidden="true">
        <rect className="budget-track" width={100} height={6} />
        <rect className="budget-used" width={percent} height={6} />
      </svg>
      {percent > 0 && percent < 1 ? '<1' : Math.round(percent)}%
    </span>
  )
}
