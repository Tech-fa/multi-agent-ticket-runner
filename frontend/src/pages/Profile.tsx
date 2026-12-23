// Profile: who you are, your token budget, and your API tokens for the trun CLI (create one, shown once; revoke).

import { useState, type FormEvent } from 'react'
import { useQuery } from '@tanstack/react-query'
import { api, messageOf } from '../api'
import { BudgetCard } from '../components/Budget'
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
        <BudgetCard />
        <ConnectAgent />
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

/** Where trun's source lives: pipx installs it straight from GitHub, no checkout needed. */
const TRUN_FROM_GITHUB = 'pipx install "git+https://github.com/Tech-fa/multi-agent-ticket-runner.git#subdirectory=cli"'

/** How to point your own coding agent (Claude Code, Cursor, Codex) at this server with the trun CLI. */
function ConnectAgent() {
  const server = window.location.origin
  // The trun this server carries (GET /api/cli): the exact version it expects. Missing on a source checkout.
  const cli = useQuery({
    queryKey: ['cli'],
    queryFn: () => api.get<{ version: string; download: string }>('/api/cli'),
    retry: false,
    staleTime: 60 * 60 * 1000,
  })
  const steps = [
    [TRUN_FROM_GITHUB, 'installs the trun command from GitHub (Python 3.10 or newer; pip install works too). trun keeps itself up to date after that'],
    ['trun login ' + server, 'opens this site to approve the machine; the API token stays in your keychain'],
    ['trun github', 'checks that gh is signed in; your GitHub token never leaves this machine'],
    ['trun agent claude', 'or cursor, or codex: the agent trun runs for you'],
    ['trun work', 'takes tickets, reviews and merges one after another until you press Ctrl-C'],
  ]
  return (
    <section className="panel">
      <h2>Connect your agent</h2>
      <p className="hint">Your agent runs on your machine, with your own logins. <code>trun</code> takes a job, prepares a clone, starts the agent, streams its output to each ticket's Log and cleans up when it stops.</p>
      <ol className="rows">
        {steps.map(([command, why]) => (
          <li key={command}><span className="grow"><code>{command}</code><br /><span className="hint">{why}</span></span></li>
        ))}
      </ol>
      {cli.data && (
        <p className="hint">Or install the exact version this server expects (trun {cli.data.version}) straight from it: <code>pipx install {server + cli.data.download}</code></p>
      )}
      <p className="hint">To work in your own agent session instead: <code>trun next</code> prints the brief and the clone&apos;s path, and the agent finishes with <code>trun report …</code>. See <code>docs/agents.md</code>.</p>
    </section>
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
