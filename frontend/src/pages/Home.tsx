import { Link, Navigate } from 'react-router-dom'
import { messageOf } from '../api'
import { Shell } from '../components/Shell'
import { useProjects, useSession, useTitle } from '../hooks'

/** "/": the current project's board; else, for the admin, the empty state; for anyone else, Join a project. */
export function HomePage() {
  const projects = useProjects()
  const session = useSession()
  useTitle('')
  const current = projects.data?.current_id ?? null
  if (current !== null) {
    return <Navigate to={`/projects/${current}/board`} replace />
  }
  if (projects.isSuccess && session.data?.user && session.data.user.role !== 'admin') {
    return <Navigate to="/join" replace />
  }
  return (
    <Shell section="">
      {(projects.isPending || session.isPending) && <p className="lede">Loading…</p>}
      {projects.isError && <p className="banner" role="alert">{messageOf(projects.error)}</p>}
      {projects.isSuccess && session.data?.user?.role === 'admin' && (
        <div className="empty-state">
          <h1>Create a project</h1>
          <p className="lede">Each project has its own directory, board, skills, and knowledge hub. The agent reads that project's skills and knowledge, and works in that directory.</p>
          <Link className="button-link" to="/projects/new">Create project</Link>
        </div>
      )}
    </Shell>
  )
}
