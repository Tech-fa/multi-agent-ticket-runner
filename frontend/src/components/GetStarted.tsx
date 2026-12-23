import { useState } from 'react'
import { Link } from 'react-router-dom'
import { checklistDismissed, dismissChecklist } from '../onboarding'

export function GetStarted({ userId, hasProject, hasAgent, hasTicket, projectId, canAddTicket }: {
  userId: number
  hasProject: boolean
  hasAgent: boolean
  hasTicket: boolean
  projectId: number
  canAddTicket: boolean
}) {
  const [hidden, setHidden] = useState(() => checklistDismissed(userId))
  const finished = hasProject && hasAgent && hasTicket
  if (hidden || finished) {
    return null
  }

  function dismiss() {
    dismissChecklist(userId)
    setHidden(true)
  }

  const ticketTo = projectId > 0 ? `/projects/${projectId}/board?new=1` : '/'

  return (
    <section className="get-started" aria-labelledby="get-started-title">
      <div className="get-started-head">
        <h2 id="get-started-title">Get started</h2>
        <button type="button" className="text" onClick={dismiss}>Dismiss</button>
      </div>
      <ol className="get-started-steps">
        <li className={hasProject ? 'done' : ''}>
          <span className="get-started-mark" aria-hidden="true">{hasProject ? '✓' : '1'}</span>
          <div className="get-started-body">
            <p>Create or join a project</p>
            {!hasProject && (
              <p className="get-started-choices">
                <Link className="button-link" to="/projects/new">Create a project</Link>
                <Link className="button-link secondary-link" to="/join">Join a project</Link>
              </p>
            )}
          </div>
        </li>
        <li className={hasAgent ? 'done' : ''}>
          <span className="get-started-mark" aria-hidden="true">{hasAgent ? '✓' : '2'}</span>
          <div className="get-started-body">
            <p>Connect your agent</p>
            {!hasAgent && <Link className="button-link" to="/connect">Connect your agent</Link>}
          </div>
        </li>
        <li className={hasTicket ? 'done' : ''}>
          <span className="get-started-mark" aria-hidden="true">{hasTicket ? '✓' : '3'}</span>
          <div className="get-started-body">
            <p>Add your first ticket</p>
            {!hasTicket && canAddTicket && projectId > 0 && (
              <Link className="button-link" to={ticketTo}>Add your first ticket</Link>
            )}
          </div>
        </li>
      </ol>
    </section>
  )
}

/** First screen when the signed-in person has no project yet. */
export function NoProjectStart({ userId, hasAgent }: { userId: number; hasAgent: boolean }) {
  return (
    <main className="page">
      <h1>Get started</h1>
      <p className="lede">Create a project for a repository you can push to, or join one a teammate already made.</p>
      <p className="get-started-choices">
        <Link className="button-link" to="/projects/new">Create a project</Link>
        <Link className="button-link secondary-link" to="/join">Join a project</Link>
      </p>
      <GetStarted
        userId={userId}
        hasProject={false}
        hasAgent={hasAgent}
        hasTicket={false}
        projectId={0}
        canAddTicket={false}
      />
    </main>
  )
}
