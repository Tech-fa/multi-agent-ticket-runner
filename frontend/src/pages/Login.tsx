import { useEffect, useState, type FormEvent } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { Navigate, useLocation, useNavigate, useSearchParams } from 'react-router-dom'
import { getSession, githubStartUrl, login, messageOf } from '../api'
import { AppBrand } from '../components/AppBrand'
import { useTitle } from '../hooks'

export function LoginPage() {
  const session = useQuery({ queryKey: ['session'], queryFn: getSession, staleTime: 0 })
  const [username, setUsername] = useState('')
  const [password, setPassword] = useState('')
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const navigate = useNavigate()
  const location = useLocation()
  const [params] = useSearchParams()
  const client = useQueryClient()
  const rawFrom = (location.state as { from?: string } | null)?.from ?? params.get('next') ?? '/'
  const from = rawFrom.startsWith('/') && !rawFrom.startsWith('//') && rawFrom !== '/login' ? rawFrom : '/'
  // The GitHub callback sends failures back here as ?error=.
  const callbackError = params.get('error') ?? ''
  useTitle('')

  useEffect(() => {
    document.body.className = 'gate'
  }, [])

  if (session.data?.signed_in) {
    return <Navigate to={from} replace />
  }

  async function submit(event: FormEvent) {
    event.preventDefault()
    setBusy(true)
    setError('')
    try {
      const state = await login(username, password)
      client.clear()
      client.setQueryData(['session'], state)
      navigate(from, { replace: true })
    } catch (e) {
      setError(messageOf(e))
    } finally {
      setBusy(false)
    }
  }

  const data = session.data
  return (
    <main className="login">
      <h1><AppBrand logoSize={32} /></h1>
      <p className="lede">Sign in to see your project's board.</p>
      {data && !data.configured && <p className="error" role="alert">This app is not configured. Set GITHUB_CLIENT_ID and GITHUB_CLIENT_SECRET (or the break-glass APP_USERNAME and APP_PASSWORD) in .env.</p>}
      {session.isError && <p className="error" role="alert">{messageOf(session.error)}</p>}
      {callbackError !== '' && <p className="error" role="alert">{callbackError}</p>}
      {error !== '' && <p className="error" role="alert">{error}</p>}
      {data?.github_enabled && (
        <a className="button-link github-login" href={githubStartUrl(from)}>Sign in with GitHub</a>
      )}
      {data?.password_enabled && (
        <form onSubmit={(e) => void submit(e)} className={data.github_enabled ? 'login-fallback' : undefined}>
          {data.github_enabled && <p className="hint">Or the break-glass admin login:</p>}
          <label htmlFor="username">Username</label>
          <input id="username" name="username" autoComplete="username" required value={username} onChange={(e) => setUsername(e.target.value)} />
          <label htmlFor="password">Password</label>
          <input id="password" name="password" type="password" autoComplete="current-password" required value={password} onChange={(e) => setPassword(e.target.value)} />
          <button type="submit" disabled={busy}>Log in</button>
        </form>
      )}
    </main>
  )
}
