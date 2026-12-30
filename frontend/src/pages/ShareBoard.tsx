// A view-only share link: signed-out visitors read the board and a ticket. Signed-in visitors go to the real board.

import { useQuery } from '@tanstack/react-query'
import { Navigate, useNavigate, useParams, useSearchParams } from 'react-router-dom'
import { publicGet } from '../api'
import { Dialog } from '../components/Dialog'
import { useSession, useTitle } from '../hooks'
import { priorityLabel } from '../priority'
import type { PublicBoard, ShareTicket } from '../types'
import { PublicChrome, PublicColumns, UnavailableBoard } from './PublicBoard'

export function ShareBoardPage() {
  const code = useParams().code ?? ''
  const session = useSession()
  const [params, setParams] = useSearchParams()
  const ticketKey = params.get('ticket') ?? ''
  const navigate = useNavigate()

  const share = useQuery({
    queryKey: ['share-board', code],
    queryFn: () => publicGet<PublicBoard | { redirect: string }>(`/api/share/${encodeURIComponent(code)}`),
    enabled: code !== '' && session.isSuccess,
    refetchInterval: 30_000,
    retry: false,
  })
  // Signed in, the server sends members to the real board. Someone outside a hidden project gets the shared board.
  const reads = session.data?.signed_in !== true || (share.data !== undefined && 'name' in share.data)
  const ticket = useQuery({
    queryKey: ['share-ticket', code, ticketKey],
    queryFn: () => publicGet<ShareTicket | { redirect: string }>(
      `/api/share/${encodeURIComponent(code)}/tickets/${encodeURIComponent(ticketKey)}`,
    ),
    enabled: code !== '' && ticketKey !== '' && session.isSuccess && reads,
    refetchInterval: 30_000,
    retry: false,
  })

  const redirect = share.data && 'redirect' in share.data ? share.data.redirect : ''
  const ticketRedirect = ticket.data && 'redirect' in ticket.data ? ticket.data.redirect : ''
  useTitle(share.data && 'name' in share.data ? share.data.name : 'Board')

  if (session.data?.signed_in && (redirect !== '' || ticketRedirect !== '')) {
    const to = ticketKey !== '' && ticketRedirect !== ''
      ? ticketRedirect
      : ticketKey !== ''
        ? redirect.replace(/\/board$/, '/board?edit=' + encodeURIComponent(ticketKey))
        : redirect
    return <Navigate to={to} replace />
  }

  if (session.isPending || (session.isSuccess && share.isPending)) {
    return (
      <PublicChrome>
        <main className="public-main"><p className="lede">Loading…</p></main>
      </PublicChrome>
    )
  }

  if (share.isError || (share.data !== undefined && 'redirect' in share.data && !session.data?.signed_in)) {
    return <UnavailableBoard />
  }

  const board = share.data && 'name' in share.data ? share.data : undefined

  return (
    <PublicChrome>
      <main className="public-main">
        {board && (
          <>
            <h1>{board.name}</h1>
            <PublicColumns
              board={board}
              onOpen={(key) => {
                const next = new URLSearchParams(params)
                next.set('ticket', key)
                setParams(next)
              }}
            />
          </>
        )}
      </main>
      {ticketKey !== '' && ticket.data && 'key' in ticket.data && (
        <Dialog title={ticket.data.key} onClose={() => {
          const next = new URLSearchParams(params)
          next.delete('ticket')
          setParams(next)
          navigate({ search: next.toString() === '' ? '' : '?' + next.toString() }, { replace: true })
        }} wide>
          <div className="modal-body share-ticket">
            <ShareTicketView ticket={ticket.data} />
          </div>
        </Dialog>
      )}
      {ticketKey !== '' && ticket.isError && (
        <Dialog title="Ticket" onClose={() => setParams({})}>
          <div className="modal-body"><p>This board is not available.</p></div>
        </Dialog>
      )}
    </PublicChrome>
  )
}

function ShareTicketView({ ticket }: { ticket: ShareTicket }) {
  return (
    <>
      <h2 className="issue-summary">{ticket.title}</h2>
      <p>
        <span className="chip">{ticket.status}</span>
        {ticket.priority !== '' && <span className={'chip chip-' + ticket.priority}>{priorityLabel(ticket.priority)}</span>}
        {ticket.epic !== '' && <span className="chip">{ticket.epic}</span>}
      </p>
      {(ticket.label ?? '') !== '' && (
        <div className="human-need">
          <p className="human-need-label">{ticket.label}</p>
          {ticket.progress !== '' && <p className="human-need-progress">{ticket.progress}</p>}
          {ticket.action !== '' && <p>What you need to do: {ticket.action}</p>}
          {ticket.pr_url && (
            <p><a href={ticket.pr_url} target="_blank" rel="noopener noreferrer">Open the pull request</a></p>
          )}
          {ticket.next !== '' && <p>What happens next: {ticket.next}</p>}
        </div>
      )}
      {ticket.details !== '' && <p className="pre-line">{ticket.details}</p>}
      {ticket.goal !== '' && (
        <>
          <h3>Goal</h3>
          <p className="pre-line">{ticket.goal}</p>
        </>
      )}
      {(ticket.scope.in.length > 0 || ticket.scope.out.length > 0) && (
        <>
          <h3>Scope</h3>
          {ticket.scope.in.length > 0 && <ul>{ticket.scope.in.map((line) => <li key={line}>{line}</li>)}</ul>}
          {ticket.scope.out.length > 0 && (
            <>
              <p className="hint">Out of scope</p>
              <ul>{ticket.scope.out.map((line) => <li key={line}>{line}</li>)}</ul>
            </>
          )}
        </>
      )}
      {ticket.dependencies.length > 0 && (
        <>
          <h3>Dependencies</h3>
          <p>{ticket.dependencies.join(', ')}</p>
        </>
      )}
      {ticket.acceptance_criteria.length > 0 && (
        <>
          <h3>Acceptance criteria</h3>
          <ul>
            {ticket.acceptance_criteria.map((ac) => (
              <li key={ac.id || ac.criterion}>
                {ac.id !== '' && <strong>{ac.id}: </strong>}
                {ac.criterion}
                {ac.verification !== '' && <span className="hint"> — {ac.verification}</span>}
                {ac.threshold !== '' && <span className="hint"> ({ac.threshold})</span>}
              </li>
            ))}
          </ul>
        </>
      )}
    </>
  )
}
