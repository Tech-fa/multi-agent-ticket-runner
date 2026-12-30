// Your projects: invitations to answer, the ones you are in or asked to join (leave or cancel), and a form to ask
// to join another.

import { useState, type FormEvent } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { Link } from 'react-router-dom'
import { api, messageOf } from '../api'
import { ConfirmDialog } from '../components/ConfirmDialog'
import { Shell } from '../components/Shell'
import { useFlash } from '../flashContext'
import { useMyInvitations, useSession, useTitle } from '../hooks'
import type { Membership, MyInvitation } from '../types'
import { useRun } from '../useRun'

interface Directory {
  projects: { id: number; name: string }[]
}

export function JoinPage() {
  const session = useSession()
  const directory = useQuery({ queryKey: ['directory'], queryFn: () => api.get<Directory>('/api/projects/directory') })
  useTitle('Your projects')
  const memberships = session.data?.memberships ?? []
  const current = memberships.filter((m) => m.status === 'approved' || m.status === 'pending')
  const taken = new Set(current.map((m) => m.project_id))
  const rejected = memberships.filter((m) => m.status === 'rejected')
  const open = (directory.data?.projects ?? []).filter((p) => !taken.has(p.id))
  const isAdmin = session.data?.user?.role === 'admin'
  const invitations = useMyInvitations(session.data?.signed_in === true && !isAdmin)

  return (
    <Shell section="join">
      <main className="page">
        <h1>Your projects</h1>
        {session.isPending && <p className="hint">Loading…</p>}
        {isAdmin && <p className="lede">You are the admin: you see every project already.</p>}
        {!isAdmin && session.data && (
          <>
            {invitations.isError && <p className="error" role="alert">{messageOf(invitations.error)}</p>}
            {(invitations.data?.invitations ?? []).map((i) => <InvitationCard key={i.id} invitation={i} />)}
            {current.map((m) => <Current key={m.project_id} membership={m} />)}
            {rejected.map((m) => (
              <p key={m.project_id} className="banner" role="status">
                Your request to join {m.project_name} was declined{m.decision_note !== '' ? ': ' + m.decision_note : '.'}
              </p>
            ))}
            <h2>Join a project</h2>
            <p className="lede">Ask to join as many projects as you like. Each project&apos;s owners approve its requests. A hidden project is not listed: its owners invite you. You can also <Link to="/projects/new">create a project</Link> for a GitHub repository you can push to.</p>
            {directory.isError && <p className="error" role="alert">{messageOf(directory.error)}</p>}
            {directory.data && open.length === 0 && <p className="hint">There is no other project to join right now.</p>}
            {open.length > 0 && <JoinForm key={open.map((p) => p.id).join(',')} projects={open} />}
          </>
        )}
      </main>
    </Shell>
  )
}

function InvitationCard({ invitation }: { invitation: MyInvitation }) {
  const { run, busy } = useRun()
  const answer = (what: 'accept' | 'decline') => () => void run(() => api.post(`/api/invitations/${invitation.id}/${what}`))
  return (
    <section className="panel">
      <h2>{invitation.project_name}</h2>
      <p><strong>{invitation.invited_by}</strong> invites you to this project. You become a member when you accept.</p>
      <p className="share-actions">
        <button type="button" disabled={busy} onClick={answer('accept')}>Accept</button>
        <button type="button" className="secondary" disabled={busy} onClick={answer('decline')}>Decline</button>
      </p>
    </section>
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
      <label htmlFor="join-note">Note for the owners <span className="hint">optional</span>
        <textarea id="join-note" rows={3} maxLength={500} value={note} onChange={(e) => setNote(e.target.value)} />
      </label>
      <button type="submit" disabled={busy || projectId === ''}>Ask to join</button>
    </form>
  )
}

function Current({ membership }: { membership: Membership }) {
  const { run, busy } = useRun()
  const flash = useFlash()
  const client = useQueryClient()
  const pending = membership.status === 'pending'
  const [confirmLeave, setConfirmLeave] = useState(false)
  const leave = () => run(() => api.post(`/api/projects/${membership.project_id}/leave`))

  return (
    <section className="panel">
      <h2>{membership.project_name}</h2>
      {pending ? (
        <>
          <p>Waiting for the project's owners to approve your request (sent {membership.requested_at.slice(0, 10)}).</p>
          {membership.note !== '' && <p className="hint">Your note: {membership.note}</p>}
          <button type="button" className="secondary" disabled={busy} onClick={() => void leave()}>Cancel the request</button>
        </>
      ) : (
        <>
          <p>You are {membership.role === 'owner' ? 'an owner' : 'a member'} of this project.{membership.role === 'member' ? ' You can read everything; its owners change tickets and requirements.' : ''}</p>
          <p><Link to={`/projects/${membership.project_id}/board`}>Open the board</Link></p>
          <button type="button" className="danger" disabled={busy} onClick={() => setConfirmLeave(true)}>Leave {membership.project_name}</button>
          {confirmLeave && (
            <ConfirmDialog
              title={`Leave ${membership.project_name}?`}
              confirmLabel={`Leave ${membership.project_name}`}
              onClose={() => setConfirmLeave(false)}
              onConfirm={async () => {
                const result = await api.post<{ notice: string }>(`/api/projects/${membership.project_id}/leave`)
                flash.showNotice(result.notice)
                await client.invalidateQueries()
              }}
            >
              <p>You will leave <strong>{membership.project_name}</strong>. To come back you ask to join again, or, when the project is hidden, need a new invitation.</p>
            </ConfirmDialog>
          )}
        </>
      )}
    </section>
  )
}
