// Profile: who you are, the email used for notifications, and API tokens for the trun CLI.

import { useEffect, useState, type FormEvent } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { Link, useSearchParams } from 'react-router-dom'
import { api, messageOf } from '../api'
import { ConfirmDialog } from '../components/ConfirmDialog'
import { Avatar, Shell } from '../components/Shell'
import { useFlash } from '../flashContext'
import { useSession, useTitle } from '../hooks'
import type { ApiToken } from '../types'
import { useRun } from '../useRun'

export function ProfilePage() {
  const session = useSession()
  const tokens = useQuery({ queryKey: ['tokens'], queryFn: () => api.get<{ tokens: ApiToken[] }>('/api/tokens') })
  useTitle('Profile')
  const user = session.data?.user
  const [params] = useSearchParams()
  const flash = useFlash()
  const emailStatus = params.get('email')
  const emailError = params.get('error')

  useEffect(() => {
    if (emailStatus === 'confirmed') flash.showNotice('Notification email confirmed.')
    if (emailStatus === 'error') flash.showError(emailError || 'That confirmation link is not valid.')
  }, [emailStatus, emailError, flash])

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
        {user && <NotifyEmail />}
        <section className="panel">
          <h2>Connect your agent</h2>
          <p className="hint">Pick Claude Code, Grok Build or Codex, or add another coding agent, copy the commands, and wait until your agent connects.</p>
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
  const flash = useFlash()
  const client = useQueryClient()
  const [confirmRevoke, setConfirmRevoke] = useState(false)
  return (
    <li>
      <span className="grow">
        <strong>{token.machine}</strong> <code>{token.prefix}…</code>
        <br />
        <span className="hint">Made {token.created_at.slice(0, 10)} · {token.last_used_at === '' ? 'never used' : 'last used ' + token.last_used_at.slice(0, 16).replace('T', ' ') + (token.last_used_address ? ' from ' + token.last_used_address : '')}</span>
      </span>
      <button type="button" className="danger" onClick={() => setConfirmRevoke(true)}>Revoke</button>
      {confirmRevoke && (
        <ConfirmDialog
          title={`Revoke ${token.machine}?`}
          confirmLabel="Revoke"
          onClose={() => setConfirmRevoke(false)}
          onConfirm={async () => {
            const result = await api.del<{ notice: string }>(`/api/tokens/${token.id}`)
            flash.showNotice(result.notice)
            await client.invalidateQueries()
          }}
        >
          <p>
            <strong>{token.machine}</strong> will be signed out and its agent will stop taking tickets.
          </p>
        </ConfirmDialog>
      )}
    </li>
  )
}

function NotifyEmail() {
  const session = useSession()
  const flash = useFlash()
  const client = useQueryClient()
  const { run, busy } = useRun()
  const notify = session.data?.notify_email ?? ''
  const github = session.data?.github_email ?? ''
  const pending = session.data?.notify_email_pending ?? ''
  const [email, setEmail] = useState(notify)
  const [seenNotify, setSeenNotify] = useState(notify)
  if (notify !== seenNotify) {
    setSeenNotify(notify)
    setEmail(notify)
  }

  async function submit(event: FormEvent) {
    event.preventDefault()
    const result = await run(() => api.post<{ notice: string }>('/api/profile/email', { email }))
    if (result !== undefined) {
      flash.showNotice(result.notice)
      await client.invalidateQueries({ queryKey: ['session'] })
    }
  }

  const shown = notify !== '' ? notify : (github !== '' ? github + ' (public GitHub email)' : 'none')

  return (
    <section className="panel">
      <h2>Email for notifications</h2>
      <p className="hint">Empty means the public GitHub email, shown as such. A sign-in never changes this. A new address is used only after you open the link sent to it, valid for 24 hours.</p>
      <p>Current: {shown}</p>
      {pending !== '' && <p className="hint">Waiting for confirmation of {pending}.</p>}
      {session.data?.email_enabled === false && <p className="hint">This server is not sending email.</p>}
      <form onSubmit={(e) => void submit(e)}>
        <label htmlFor="notify-email">Email for notifications
          <input id="notify-email" type="text" inputMode="email" autoComplete="email" maxLength={200} placeholder={github !== '' ? github : 'you@example.com'} value={email} onChange={(e) => setEmail(e.target.value)} />
        </label>
        <button type="submit" disabled={busy}>Save</button>
      </form>
    </section>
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
