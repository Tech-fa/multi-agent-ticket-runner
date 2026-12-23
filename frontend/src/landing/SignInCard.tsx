import { useState, type FormEvent } from 'react'
import { githubStartUrl } from '../api'

function GitHubMark() {
  return (
    <svg viewBox="0 0 16 16" width="18" height="18" aria-hidden="true">
      <path fill="currentColor" d="M8 0C3.58 0 0 3.58 0 8c0 3.54 2.29 6.53 5.47 7.59.4.07.55-.17.55-.38 0-.19-.01-.82-.01-1.49-2.01.37-2.53-.49-2.69-.94-.09-.23-.48-.94-.82-1.13-.28-.15-.68-.52-.01-.53.63-.01 1.08.58 1.23.82.72 1.21 1.87.87 2.33.66.07-.52.28-.87.51-1.07-1.78-.2-3.64-.89-3.64-3.95 0-.87.31-1.59.82-2.15-.08-.2-.36-1.02.08-2.12 0 0 .67-.21 2.2.82.64-.18 1.32-.27 2-.27s1.36.09 2 .27c1.53-1.04 2.2-.82 2.2-.82.44 1.1.16 1.92.08 2.12.51.56.82 1.27.82 2.15 0 3.07-1.87 3.75-3.65 3.95.29.25.54.73.54 1.48 0 1.07-.01 1.93-.01 2.2 0 .21.15.46.55.38A8.01 8.01 0 0 0 16 8c0-4.42-3.58-8-8-8z" />
    </svg>
  )
}

type Props = {
  from: string
  githubEnabled: boolean
  passwordEnabled: boolean
  configured: boolean | undefined
  sessionError: string
  callbackError: string
  loginError: string
  busy: boolean
  username: string
  password: string
  onUsername: (value: string) => void
  onPassword: (value: string) => void
  onSubmit: (event: FormEvent) => void
}

export function SignInCard({
  from,
  githubEnabled,
  passwordEnabled,
  configured,
  sessionError,
  callbackError,
  loginError,
  busy,
  username,
  password,
  onUsername,
  onPassword,
  onSubmit,
}: Props) {
  const [adminOpen, setAdminOpen] = useState(false)
  const showForm = passwordEnabled && (!githubEnabled || adminOpen)

  return (
    <div className="signin" id="signin">
      <h2>Sign in to T-run</h2>
      <p className="signin-line">Open your board, or join a project.</p>
      {configured === false && (
        <p className="error" role="alert">This app is not configured. Set GITHUB_CLIENT_ID and GITHUB_CLIENT_SECRET (or APP_USERNAME and APP_PASSWORD) in .env.</p>
      )}
      {sessionError !== '' && <p className="error" role="alert">{sessionError}</p>}
      {callbackError !== '' && <p className="error" role="alert">{callbackError}</p>}
      {loginError !== '' && <p className="error" role="alert">{loginError}</p>}
      {githubEnabled && (
        <a className="signin-github" href={githubStartUrl(from)}>
          <GitHubMark />
          Sign in with GitHub
        </a>
      )}
      {passwordEnabled && githubEnabled && !adminOpen && (
        <button type="button" className="signin-admin" aria-expanded="false" onClick={() => setAdminOpen(true)}>
          Admin sign-in
        </button>
      )}
      {showForm && (
        <form onSubmit={onSubmit}>
          <label htmlFor="username">Username</label>
          <input id="username" name="username" autoComplete="username" required value={username} onChange={(e) => onUsername(e.target.value)} />
          <label htmlFor="password">Password</label>
          <input id="password" name="password" type="password" autoComplete="current-password" required value={password} onChange={(e) => onPassword(e.target.value)} />
          <button type="submit" disabled={busy}>Log in</button>
        </form>
      )}
      <p className="signin-note">Signing in shares only your GitHub profile. It gives no access to your code.</p>
    </div>
  )
}
