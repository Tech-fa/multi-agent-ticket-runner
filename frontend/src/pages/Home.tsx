import { useEffect } from 'react'
import { Navigate } from 'react-router-dom'
import { messageOf } from '../api'
import { NoProjectStart } from '../components/GetStarted'
import { Shell } from '../components/Shell'
import { useMyAgent, useProjects, useSession, useTitle } from '../hooks'
import { LoginPage } from './Login'

/** "/": the current project's board; else the Get started screen with Create a project and Join a project. */
export function HomePage() {
  const session = useSession()
  useTitle('')
  const signedOut = !session.isPending && !session.data?.signed_in
  useEffect(() => {
    if (session.isPending || signedOut) document.body.className = 'landing-page'
  }, [session.isPending, signedOut])
  if (session.isPending) {
    return <div className="landing" />
  }
  if (!session.data?.signed_in) {
    return <LoginPage />
  }
  return <SignedInHome />
}

function SignedInHome() {
  const projects = useProjects()
  const session = useSession()
  const mine = useMyAgent(true)
  const current = projects.data?.current_id ?? null
  if (current !== null) {
    return <Navigate to={`/projects/${current}/board`} replace />
  }
  const userId = session.data?.user?.id ?? 0
  return (
    <Shell section="">
      {(projects.isPending || session.isPending || mine.isPending) && <p className="lede">Loading…</p>}
      {projects.isError && <p className="banner" role="alert">{messageOf(projects.error)}</p>}
      {mine.isError && <p className="banner" role="alert">{messageOf(mine.error)}</p>}
      {projects.isSuccess && userId > 0 && !mine.isPending && (
        <NoProjectStart userId={userId} hasAgent={mine.data?.connected === true} />
      )}
    </Shell>
  )
}
