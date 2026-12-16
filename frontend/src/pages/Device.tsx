// /device: approve a `trun login`. Type the code the CLI shows, check the machine name, approve.

import { useState, type FormEvent } from 'react'
import { useSearchParams } from 'react-router-dom'
import { api, messageOf } from '../api'
import { Shell } from '../components/Shell'
import { useTitle } from '../hooks'
import type { DeviceInfo } from '../types'
import { useRun } from '../useRun'

export function DevicePage() {
  const [params] = useSearchParams()
  const [code, setCode] = useState(params.get('code') ?? '')
  const [found, setFound] = useState<DeviceInfo | null>(null)
  const [error, setError] = useState('')
  const [approved, setApproved] = useState('')
  const [looking, setLooking] = useState(false)
  const { run, busy } = useRun()
  useTitle('Approve a device')

  async function lookUp(event: FormEvent) {
    event.preventDefault()
    setLooking(true)
    setError('')
    setFound(null)
    try {
      setFound(await api.get<DeviceInfo>('/api/device', { user_code: code }))
    } catch (e) {
      setError(messageOf(e))
    } finally {
      setLooking(false)
    }
  }

  async function approve() {
    if (found === null) {
      return
    }
    const result = await run(() => api.post<{ machine: string }>('/api/device/approve', { user_code: found.user_code }))
    if (result !== undefined) {
      setApproved(result.machine)
      setFound(null)
      setCode('')
    }
  }

  return (
    <Shell section="device">
      <main className="page">
        <h1>Approve a device</h1>
        <p className="lede">Running <code>trun login</code> shows a code. Type it here to let that machine act as you. Only approve a code you started yourself.</p>
        {approved !== '' && <p className="notice" role="status">{approved} is signed in. You can close this page.</p>}
        {error !== '' && <p className="error" role="alert">{error}</p>}
        <form className="panel" onSubmit={(e) => void lookUp(e)}>
          <label htmlFor="user-code">Code
            <input id="user-code" className="device-code" autoComplete="off" autoCapitalize="characters" spellCheck={false} maxLength={12} required placeholder="ABCD-EFGH" value={code} onChange={(e) => setCode(e.target.value)} />
          </label>
          <button type="submit" disabled={looking}>Continue</button>
        </form>
        {found !== null && (
          <section className="panel">
            <h2>Sign in {found.machine}?</h2>
            <p>The <code>trun</code> CLI on <strong>{found.machine}</strong> gets an API token that acts as you. You can revoke it on your Profile page.</p>
            <div className="token-value">
              <button type="button" disabled={busy} onClick={() => void approve()}>Approve</button>
              <button type="button" className="ghost" onClick={() => setFound(null)}>Cancel</button>
            </div>
          </section>
        )}
      </main>
    </Shell>
  )
}
