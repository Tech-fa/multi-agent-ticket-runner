// Profile: who you are and your API tokens for the trun CLI (create one, shown once; revoke).

import { useState, type FormEvent } from 'react'
import { useQuery } from '@tanstack/react-query'
import { Link } from 'react-router-dom'
import { api, messageOf } from '../api'
import { Avatar, Shell } from '../components/Shell'
import { useSession, useTitle } from '../hooks'
import type { ApiToken } from '../types'
import { useRun } from '../useRun'

export function ProfilePage() {
  const session = useSession()
  const tokens = useQuery({ queryKey: ['tokens'], queryFn: () => api.get<{ tokens: ApiToken[] }>('/api/tokens') })
  useTitle('Profile')
  const user = session.data?.user

  return (
    <Shell section="profile">
      <main className="page">
        <h1>Profile</h1>
        {user && (
          <section className="panel">
            <div className="sidenav-user">
              <Avatar user={user} />
              <span className="who">{user.login}{user.name !== '' && user.name !== user.login ? ' · ' + user.name : ''}</span>
            </div>
            <p className="hint">{user.role === 'admin' ? 'Admin: you see and change every project.' : 'Signed in with GitHub. The server only knows who you are; it has no access to your repositories.'}</p>
          </section>
        )}
        <section className="panel">
          <h2>Connect your agent</h2>
          <p className="hint">Pick Claude Code, Cursor or Codex, copy the commands, and wait until your agent connects.</p>
          <p><Link className="button-link" to="/connect">Connect your agent</Link></p>
        </section>
        <section className="panel">
          <h2>API tokens</h2>
          <p className="hint">The <code>trun</code> CLI uses a token to act as you. <code>trun login</code> makes one for its machine; you can also make one here. Revoke a token you no longer use.</p>
          {tokens.isError && <p className="error" role="alert">{messageOf(tokens.error)}</p>}
          {tokens.data && tokens.data.tokens.length === 0 && <p className="hint">No tokens yet.</p>}
          {tokens.data && tokens.data.tokens.length > 0 && (
            <ul className="rows">
              {tokens.data.tokens.map((t) => <TokenRow key={t.id} token={t} />)}
            </ul>
          )}
          <NewToken />
        </section>
      </main>
    </Shell>
  )
}

function TokenRow({ token }: { token: ApiToken }) {
  const { run, busy } = useRun()
  return (
    <li>
      <span className="grow">
        <strong>{token.machine}</strong> <code>{token.prefix}…</code>
        <br />
        <span className="hint">Made {token.created_at.slice(0, 10)} · {token.last_used_at === '' ? 'never used' : 'last used ' + token.last_used_at.slice(0, 16).replace('T', ' ')}</span>
      </span>
      <button type="button" className="danger" disabled={busy} onClick={() => void run(() => api.del(`/api/tokens/${token.id}`))}>Revoke</button>
    </li>
  )
}

function NewToken() {
  const [machine, setMachine] = useState('')
  const [made, setMade] = useState('')
  const [copied, setCopied] = useState(false)
  const { run, busy } = useRun()

  async function submit(event: FormEvent) {
    event.preventDefault()
    const result = await run(() => api.post<{ token: string }>('/api/tokens', { machine }))
    if (result !== undefined) {
      setMade(result.token)
      setMachine('')
      setCopied(false)
    }
  }

  async function copy() {
    try {
      await navigator.clipboard.writeText(made)
      setCopied(true)
    } catch {
      setCopied(false)
    }
  }

  return (
    <>
      {made !== '' && (
        <div className="notice" role="status">
          <p>Copy this token now. It is not shown again.</p>
          <div className="token-value">
            <code>{made}</code>
            <button type="button" className="secondary" onClick={() => void copy()}>{copied ? 'Copied' : 'Copy'}</button>
          </div>
        </div>
      )}
      <form onSubmit={(e) => void submit(e)}>
        <label htmlFor="token-machine">Machine name
          <input id="token-machine" maxLength={80} required placeholder="e.g. work-laptop" value={machine} onChange={(e) => setMachine(e.target.value)} />
        </label>
        <button type="submit" disabled={busy}>Make a token</button>
      </form>
    </>
  )
}
