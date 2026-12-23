import { type FormEvent } from 'react'

type Props = {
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
  onClose: () => void
}

/** Break-glass username/password, only when GitHub sign-in is off. */
export function SignInCard({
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
  onClose,
}: Props) {
  return (
    <div className="signin-layer">
      <button type="button" className="signin-backdrop" aria-label="Close sign-in" onClick={onClose} />
      <div className="signin" id="signin" role="dialog" aria-modal="true" aria-labelledby="signin-title">
        <h2 id="signin-title">Sign in to T-run</h2>
        <p className="signin-line">Open your board, or join a project.</p>
        {configured === false && (
          <p className="error" role="alert">This app is not configured. Set GITHUB_CLIENT_ID and GITHUB_CLIENT_SECRET (or APP_USERNAME and APP_PASSWORD) in .env.</p>
        )}
        {sessionError !== '' && <p className="error" role="alert">{sessionError}</p>}
        {callbackError !== '' && <p className="error" role="alert">{callbackError}</p>}
        {loginError !== '' && <p className="error" role="alert">{loginError}</p>}
        <form onSubmit={onSubmit}>
          <label htmlFor="username">Username</label>
          <input id="username" name="username" autoComplete="username" required value={username} onChange={(e) => onUsername(e.target.value)} />
          <label htmlFor="password">Password</label>
          <input id="password" name="password" type="password" autoComplete="current-password" required value={password} onChange={(e) => onPassword(e.target.value)} />
          <button type="submit" disabled={busy}>Log in</button>
        </form>
      </div>
    </div>
  )
}
