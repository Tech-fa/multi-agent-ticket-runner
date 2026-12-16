// Join a project: pick one from the directory and ask; see the request while it waits; leave or cancel.
// One project at a time.

import { useState, type FormEvent } from 'react'
import { useQuery } from '@tanstack/react-query'
import { Link } from 'react-router-dom'
import { api, messageOf } from '../api'
import { Shell } from '../components/Shell'
import { useSession, useTitle } from '../hooks'
import type { Membership } from '../types'
import { useRun } from '../useRun'

interface Directory {
  projects: { id: number; name: string }[]
}

export function JoinPage() {
  const session = useSession()
  const directory = useQuery({ queryKey: ['directory'], queryFn: () => api.get<Directory>('/api/projects/directory') })
  useTitle('Join a project')
  const memberships = session.data?.memberships ?? []
  const active = memberships.find((m) => m.status === 'approved') ?? memberships.find((m) => m.status === 'pending')
  const rejected = active === undefined ? memberships.find((m) => m.status === 'rejected') : undefined
  const isAdmin = session.data?.user?.role === 'admin'

  return (
    <Shell section="join">
      <main className="page">
        <h1>{active?.status === 'approved' ? 'Your project' : 'Join a project'}</h1>
        {session.isPending && <p className="hint">Loading…</p>}
        {isAdmin && <p className="lede">You are the admin: you see every project already.</p>}
        {!isAdmin && active !== undefined && <Current membership={active} />}
        {!isAdmin && active === undefined && session.data && (
          <>
            <p className="lede">Pick the project you want to work on. The admin approves each request. You can be in one project at a time.</p>
            {rejected && (
              <p className="banner" role="status">
                Your request to join {rejected.project_name} was declined{rejected.decision_note !== '' ? ': ' + rejected.decision_note : '.'}
              </p>
            )}
            {directory.isError && <p className="error" role="alert">{messageOf(directory.error)}</p>}
            {directory.data && directory.data.projects.length === 0 && <p className="hint">There are no projects yet. Ask the admin to create one.</p>}
            {directory.data && directory.data.projects.length > 0 && <JoinForm projects={directory.data.projects} />}
          </>
        )}
      </main>
    </Shell>
  )
}

function JoinForm({ projects }: { projects: Directory['projects'] }) {
  const [projectId, setProjectId] = useState(String(projects[0]?.id ?? ''))
  const [note, setNote] = useState('')
  const { run, busy } = useRun()

  function submit(event: FormEvent) {
    event.preventDefault()
    void run(() => api.post(`/api/projects/${Number(projectId)}/join`, { note }))
  }

  return (
    <form className="panel" onSubmit={submit}>
      <label htmlFor="join-project">Project
        <select id="join-project" required value={projectId} onChange={(e) => setProjectId(e.target.value)}>
          {projects.map((p) => <option key={p.id} value={p.id}>{p.name}</option>)}
        </select>
      </label>
      <label htmlFor="join-note">Note for the admin <span className="hint">optional</span>
        <textarea id="join-note" rows={3} maxLength={500} value={note} onChange={(e) => setNote(e.target.value)} />
      </label>
      <button type="submit" disabled={busy || projectId === ''}>Ask to join</button>
    </form>
  )
}

function Current({ membership }: { membership: Membership }) {
  const { run, busy } = useRun()
  const pending = membership.status === 'pending'
  const leave = () => run(() => api.post(`/api/projects/${membership.project_id}/leave`))

  return (
    <section className="panel">
      <h2>{membership.project_name}</h2>
      {pending ? (
        <>
          <p>Waiting for the admin to approve your request (sent {membership.requested_at.slice(0, 10)}).</p>
          {membership.note !== '' && <p className="hint">Your note: {membership.note}</p>}
          <button type="button" className="secondary" disabled={busy} onClick={() => void leave()}>Cancel the request</button>
        </>
      ) : (
        <>
          <p>You are {membership.role === 'owner' ? 'an owner' : 'a member'} of this project.{membership.role === 'member' ? ' You can read everything; its owners change tickets and requirements.' : ''}</p>
          <p><Link to={`/projects/${membership.project_id}/board`}>Open the board</Link></p>
          <button type="button" className="danger" disabled={busy} onClick={() => void leave()}>Leave {membership.project_name}</button>
        </>
      )}
    </section>
  )
}
