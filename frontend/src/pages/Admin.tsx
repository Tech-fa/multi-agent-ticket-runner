// Admin: decide join requests, and set who owns each project.

import { useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { Navigate } from 'react-router-dom'
import { api, messageOf } from '../api'
import { Avatar, Shell } from '../components/Shell'
import { useProjects, useSession, useTitle } from '../hooks'
import type { JoinRequest, Member, Project } from '../types'
import { useRun } from '../useRun'
import { GitHubAccess } from '../components/GitHubAccess'

export function AdminPage() {
  const session = useSession()
  const projects = useProjects()
  const isAdmin = session.data?.user?.role === 'admin'
  const requests = useQuery({
    queryKey: ['admin-requests'],
    queryFn: () => api.get<{ requests: JoinRequest[] }>('/api/admin/requests'),
    enabled: isAdmin,
  })
  useTitle('Admin')

  if (session.data && !isAdmin) {
    return <Navigate to="/" replace />
  }

  return (
    <Shell section="admin">
      <main className="page">
        <h1>Admin</h1>
        <section className="panel">
          <h2>Join requests</h2>
          {requests.isError && <p className="error" role="alert">{messageOf(requests.error)}</p>}
          {requests.data && requests.data.requests.length === 0 && <p className="hint">No one is waiting.</p>}
          {requests.data && requests.data.requests.length > 0 && (
            <ul className="rows">
              {requests.data.requests.map((r) => <RequestRow key={r.id} request={r} />)}
            </ul>
          )}
        </section>
        {(projects.data?.projects ?? []).map((p) => <ProjectMembers key={p.id} project={p} />)}
      </main>
    </Shell>
  )
}

function RequestRow({ request }: { request: JoinRequest }) {
  const [note, setNote] = useState('')
  const { run, busy } = useRun()
  const decide = (verb: 'approve' | 'reject') => run(() => api.post(`/api/admin/requests/${request.id}/${verb}`, { note }))

  return (
    <li>
      <Avatar user={request.user} />
      <span className="grow">
        <strong>{request.user.login}</strong> wants to join <strong>{request.project_name}</strong>
        <span className="hint"> · {request.requested_at.slice(0, 10)}</span>
        {' '}<GitHubAccess level={request.github_access} />
        {(request.github_access === 'read' || request.github_access === 'none') && (
          <><br /><span className="hint">Their agent pushes with their own GitHub login: add {request.user.login} to {request.github_repo} with write access on GitHub, or they get no work.</span></>
        )}
        {request.note !== '' && <><br /><span className="pre-line">{request.note}</span></>}
      </span>
      <form onSubmit={(e) => { e.preventDefault(); void decide('approve') }}>
        <label className="visually-hidden" htmlFor={'note-' + request.id}>Note to {request.user.login}</label>
        <input id={'note-' + request.id} maxLength={500} placeholder="Note (optional)" value={note} onChange={(e) => setNote(e.target.value)} />
        <button type="submit" disabled={busy}>Approve</button>
        <button type="button" className="danger" disabled={busy} onClick={() => void decide('reject')}>Reject</button>
      </form>
    </li>
  )
}

function ProjectMembers({ project }: { project: Project }) {
  const members = useQuery({
    queryKey: ['members', project.id],
    queryFn: () => api.get<{ members: Member[] }>(`/api/projects/${project.id}/members`),
  })
  return (
    <section className="panel">
      <h2>{project.name}</h2>
      {members.isError && <p className="error" role="alert">{messageOf(members.error)}</p>}
      {members.data && members.data.members.length === 0 && <p className="hint">No members yet.</p>}
      {members.data && members.data.members.length > 0 && (
        <ul className="rows">
          {members.data.members.map((m) => <MemberRow key={m.user.id} projectId={project.id} member={m} />)}
        </ul>
      )}
    </section>
  )
}

function MemberRow({ projectId, member }: { projectId: number; member: Member }) {
  const { run, busy } = useRun()
  const other = member.role === 'owner' ? 'member' : 'owner'
  return (
    <li>
      <Avatar user={member.user} />
      <span className="grow"><strong>{member.user.login}</strong> <span className="chip">{member.role}</span> <GitHubAccess level={member.github_access} /></span>
      <button type="button" className="secondary" disabled={busy} onClick={() => void run(() => api.put(`/api/projects/${projectId}/members/${member.user.id}`, { role: other }))}>
        Make {other}
      </button>
      <button type="button" className="danger" disabled={busy} onClick={() => void run(() => api.del(`/api/projects/${projectId}/members/${member.user.id}`))}>
        Remove
      </button>
    </li>
  )
}
