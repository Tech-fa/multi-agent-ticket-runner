import { useEffect, useState, type FormEvent } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { Navigate, useLocation, useNavigate } from 'react-router-dom'
import { getSession, login, messageOf } from '../api'
import { useTitle } from '../hooks'

export function LoginPage() {
  const session = useQuery({ queryKey: ['session'], queryFn: getSession, staleTime: 0 })
  const [username, setUsername] = useState('')
  const [password, setPassword] = useState('')
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const navigate = useNavigate()
  const location = useLocation()
  const client = useQueryClient()
  const from = (location.state as { from?: string } | null)?.from ?? '/'
  useTitle('')

  useEffect(() => {
    document.body.className = 'gate'
  }, [])

  if (session.data?.signed_in) {
    return <Navigate to={from === '/login' ? '/' : from} replace />
  }

  async function submit(event: FormEvent) {
    event.preventDefault()
    setBusy(true)
    setError('')
    try {
      const state = await login(username, password)
      client.clear()
      client.setQueryData(['session'], state)
      navigate(from === '/login' ? '/' : from, { replace: true })
    } catch (e) {
      setError(messageOf(e))
    } finally {
      setBusy(false)
    }
  }

  return (
    <main className="login">
      <h1>Ticket runner</h1>
      <p className="lede">One login. Tickets are created on the board.</p>
      {session.data && !session.data.configured && <p className="error" role="alert">This app is not configured. Copy .env.example to .env and set the login.</p>}
      {session.isError && <p className="error" role="alert">{messageOf(session.error)}</p>}
      {error !== '' && <p className="error" role="alert">{error}</p>}
      <form onSubmit={(e) => void submit(e)}>
        <label htmlFor="username">Username</label>
        <input id="username" name="username" autoComplete="username" required value={username} onChange={(e) => setUsername(e.target.value)} />
        <label htmlFor="password">Password</label>
        <input id="password" name="password" type="password" autoComplete="current-password" required value={password} onChange={(e) => setPassword(e.target.value)} />
        <button type="submit" disabled={busy}>Log in</button>
      </form>
    </main>
  )
}
