// A public project's board: name, columns, ticket key/title/priority, and Request to join. Nothing else.

import { useEffect, useState, type FormEvent, type ReactNode } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { Link, useNavigate, useSearchParams } from 'react-router-dom'
import { api, githubStartUrl, messageOf, publicGet } from '../api'
import { Dialog } from '../components/Dialog'
import { usePublicProjects, useSession, useTitle } from '../hooks'
import { site } from '../landing/site'
import { priorityLabel } from '../priority'
import type { PublicBoard as PublicBoardData } from '../types'

const UNAVAILABLE = 'This board is not available.'

export function PublicChrome({ children, projectId = 0 }: { children: ReactNode; projectId?: number }) {
  const session = useSession()
  const publicProjects = usePublicProjects()
  const list = publicProjects.data?.projects ?? []
  useEffect(() => {
    document.body.className = 'landing-page public-board'
    let robots = document.querySelector('meta[name="robots"]')
    if (robots === null) {
      robots = document.createElement('meta')
      robots.setAttribute('name', 'robots')
      document.head.appendChild(robots)
    }
    robots.setAttribute('content', 'noindex')
    return () => {
      if (document.body.className === 'landing-page public-board') document.body.className = ''
    }
  }, [])
  return (
    <div className="public-shell">
      <div className="landing">
        <header className="top">
          <a className="brand" href="/" aria-label="T-run, home">
            <img src="/logo.png" alt="" width={22} height={22} />
            {site.name}
          </a>
          <nav aria-label="Main">
            <a className="quiet" href="/">How it works</a>
            <a className="quiet" href={site.repoUrl}>GitHub</a>
            {session.data?.signed_in !== true && <a className="top-signin" href="/login">Sign in</a>}
          </nav>
        </header>
      </div>
      <div className="public-body">
        <aside className="sidenav public-sidenav" aria-labelledby="public-projects-label">
          <p className="sidenav-kicker" id="public-projects-label">Projects</p>
          <nav className="sidenav-scroll" aria-labelledby="public-projects-label">
            {publicProjects.isSuccess && list.length === 0 && <p className="sidenav-empty">No public projects</p>}
            {list.map((item) => (
              <Link
                key={item.id}
                className="project-item"
                to={`/projects/${item.id}/board`}
                title={item.name}
                aria-current={item.id === projectId ? 'page' : undefined}
              >
                <span className="project-mark" data-hue={item.hue}>{item.initials}</span>
                <span className="project-label">{item.name}</span>
              </Link>
            ))}
          </nav>
        </aside>
        {children}
      </div>
    </div>
  )
}

export function UnavailableBoard() {
  useTitle('Board')
  return (
    <PublicChrome>
      <main className="public-main">
        <h1>{UNAVAILABLE}</h1>
      </main>
    </PublicChrome>
  )
}

export function PublicBoardBody({ projectId }: { projectId: number }) {
  const session = useSession()
  const board = useQuery({
    queryKey: ['public-board', projectId],
    queryFn: () => publicGet<PublicBoardData>(`/api/public/projects/${projectId}/board`),
    enabled: projectId > 0,
    refetchInterval: 30_000,
    retry: false,
  })
  useTitle(board.data?.name ?? 'Board')
  const [params, setParams] = useSearchParams()
  const wantJoin = params.get('join') === '1'
  const membership = (session.data?.memberships ?? []).find((m) => m.project_id === projectId)
  const pending = membership?.status === 'pending'
  const [joinOpen, setJoinOpen] = useState(false)
  const showJoin = joinOpen || (wantJoin && (session.data?.signed_in ?? false) && !pending)

  if (board.isError) {
    return (
      <main className="public-main">
        <h1>{UNAVAILABLE}</h1>
      </main>
    )
  }

  return (
    <main className="public-main">
      {board.isPending && <p className="lede">Loading…</p>}
      {board.data && (
        <>
          <div className="public-head">
            <h1>{board.data.name}</h1>
            <JoinControl
              projectId={projectId}
              pending={pending}
              signedIn={session.data?.signed_in ?? false}
              githubEnabled={session.data?.github_enabled ?? false}
              open={showJoin}
              onOpen={() => setJoinOpen(true)}
              onClose={() => {
                setJoinOpen(false)
                if (wantJoin) {
                  params.delete('join')
                  setParams(params, { replace: true })
                }
              }}
            />
          </div>
          <PublicColumns board={board.data} />
        </>
      )}
    </main>
  )
}

export function PublicBoardPage({ projectId }: { projectId: number }) {
  return (
    <PublicChrome projectId={projectId}>
      <PublicBoardBody projectId={projectId} />
    </PublicChrome>
  )
}

export function PublicColumns({ board, onOpen }: { board: PublicBoardData; onOpen?: (key: string) => void }) {
  return (
    <div className="board public-columns">
      {board.columns.map((col) => (
        <section key={col.name} className="column" aria-label={col.name}>
          <h2>{col.name} <span className="count">{col.count}</span></h2>
          {col.tickets.length === 0 && <p className="empty">Nothing here.</p>}
          {col.tickets.map((ticket) => {
            const body = (
              <>
                <span className="public-key">{ticket.key}</span>
                <span className="public-title">{ticket.title}</span>
                {ticket.priority !== '' && <span className={'chip chip-' + ticket.priority}>{priorityLabel(ticket.priority)}</span>}
                {(ticket.label ?? '') !== '' && (
                  <span className="public-need">
                    <span className="human-need-label">{ticket.label}</span>
                    {ticket.progress !== '' && <span className="human-need-progress">{ticket.progress}</span>}
                    {ticket.action !== '' && <span>What you need to do: {ticket.action}</span>}
                    {ticket.pr_url && (
                      <a href={ticket.pr_url} target="_blank" rel="noopener noreferrer">Open the pull request</a>
                    )}
                    {ticket.next !== '' && <span>What happens next: {ticket.next}</span>}
                  </span>
                )}
              </>
            )
            return onOpen ? (
              <button type="button" key={ticket.key} className="public-card" onClick={() => onOpen(ticket.key)}>
                {body}
              </button>
            ) : (
              <div key={ticket.key} className="public-card">{body}</div>
            )
          })}
        </section>
      ))}
    </div>
  )
}

function JoinControl({ projectId, pending, signedIn, githubEnabled, open, onOpen, onClose }: {
  projectId: number
  pending: boolean
  signedIn: boolean
  githubEnabled: boolean
  open: boolean
  onOpen: () => void
  onClose: () => void
}) {
  const navigate = useNavigate()
  const client = useQueryClient()
  const [note, setNote] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const back = `/projects/${projectId}/board?join=1`

  if (pending) {
    return <p className="notice" role="status">Request sent. The owners will decide.</p>
  }

  function start() {
    if (!signedIn) {
      if (githubEnabled) {
        window.location.assign(githubStartUrl(back))
        return
      }
      navigate('/login?next=' + encodeURIComponent(back))
      return
    }
    onOpen()
  }

  async function submit(event: FormEvent) {
    event.preventDefault()
    setBusy(true)
    setError('')
    try {
      await api.post(`/api/projects/${projectId}/join`, { note })
      await client.invalidateQueries({ queryKey: ['session'] })
      onClose()
    } catch (e) {
      setError(messageOf(e))
    } finally {
      setBusy(false)
    }
  }

  return (
    <>
      <button type="button" onClick={start}>Request to join</button>
      {open && signedIn && (
        <Dialog title="Request to join" onClose={onClose}>
          <form className="modal-form" onSubmit={(e) => void submit(e)}>
            <div className="modal-body">
              <label htmlFor="join-note">Note for the owners <span className="hint">optional</span>
                <textarea id="join-note" rows={3} maxLength={500} value={note} onChange={(e) => setNote(e.target.value)} />
              </label>
              {error !== '' && <p className="error" role="alert">{error}</p>}
              <div className="modal-actions">
                <button type="button" className="ghost" onClick={onClose}>Cancel</button>
                <button type="submit" disabled={busy}>Send request</button>
              </div>
            </div>
          </form>
        </Dialog>
      )}
    </>
  )
}

/** Signed-in visitor who is not a member of a private project. */
export function RequestJoinPage({ projectId }: { projectId: number }) {
  const session = useSession()
  const directory = useQuery({
    queryKey: ['directory'],
    queryFn: () => api.get<{ projects: { id: number; name: string }[] }>('/api/projects/directory'),
  })
  const project = directory.data?.projects.find((p) => p.id === projectId)
  const membership = (session.data?.memberships ?? []).find((m) => m.project_id === projectId)
  const pending = membership?.status === 'pending'
  const [joinOpen, setJoinOpen] = useState(false)
  useTitle(project?.name ?? 'Board')

  if (directory.isError || (directory.isSuccess && project === undefined)) {
    return (
      <main className="public-main">
        <h1>{UNAVAILABLE}</h1>
      </main>
    )
  }

  return (
    <main className="public-main">
      {directory.isPending && <p className="lede">Loading…</p>}
      {project && (
        <>
          <div className="public-head">
            <h1>{project.name}</h1>
            <JoinControl
              projectId={projectId}
              pending={pending}
              signedIn
              githubEnabled={session.data?.github_enabled ?? false}
              open={joinOpen}
              onOpen={() => setJoinOpen(true)}
              onClose={() => setJoinOpen(false)}
            />
          </div>
        </>
      )}
    </main>
  )
}
