// Import a work items JSON file, or a requirements-only file (an exported catalogue): check it first (nothing
// imported, the counts of what would change), then import, then show the summary.

import { useState, type FormEvent } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import { Link } from 'react-router-dom'
import { api, messageOf } from '../api'
import { Dialog } from '../components/Dialog'
import { WhyField } from '../components/WhyField'
import { SENT, isProposed } from '../proposing'
import type { ImportCheck, ImportDone, Proposed, RequirementCounts } from '../types'

const RESULT_LABELS: [string, string][] = [
  ['created', 'Created'],
  ['updated', 'Updated'],
  ['unchanged', 'Unchanged'],
  ['skipped', 'Left alone (in progress, in review, or done)'],
  ['missing', 'Not in the file'],
  ['epics', 'Epics'],
]

function count(value: unknown): string {
  if (Array.isArray(value)) {
    return String(value.length) + (value.length > 0 ? ': ' + value.join(', ') : '')
  }
  if (value !== null && typeof value === 'object') {
    // skipped: {key: status}
    const keys = Object.keys(value)
    return String(keys.length) + (keys.length > 0 ? ': ' + keys.join(', ') : '')
  }
  return value === undefined || value === null ? '0' : String(value)
}

const REQUIREMENT_LABELS: [keyof RequirementCounts, string][] = [
  ['added', 'Requirements added'],
  ['updated', 'Requirements updated (the file wins)'],
  ['unchanged', 'Requirements unchanged'],
  ['removed', 'Requirements removed (from an earlier file)'],
]

function RequirementSummary({ counts }: { counts: Record<string, unknown> }) {
  return (
    <dl className="import-summary">
      {REQUIREMENT_LABELS.filter(([k]) => k !== 'removed' || count(counts[k]) !== '0').map(([k, label]) => (
        <div key={k}><dt>{label}</dt><dd>{count(counts[k])}</dd></div>
      ))}
    </dl>
  )
}

/** propose: a member's import goes to the owners for approval. */
export function ImportDialog({ projectId, onClose, propose = false }: { projectId: number; onClose: () => void; propose?: boolean }) {
  const [file, setFile] = useState<File | null>(null)
  const [error, setError] = useState('')
  const [checked, setChecked] = useState<ImportCheck | null>(null)
  const [done, setDone] = useState<ImportDone | null>(null)
  const [busy, setBusy] = useState(false)
  const [why, setWhy] = useState('')
  const [sent, setSent] = useState(false)
  const client = useQueryClient()

  async function send(check: boolean) {
    if (file === null) {
      setError('Choose a work items or requirements JSON file.')
      return
    }
    setBusy(true)
    setError('')
    const form = new FormData()
    form.append('work_items', file)
    if (propose && !check && why.trim() !== '') {
      form.append('reason', why.trim())
    }
    try {
      if (check) {
        setChecked(await api.post<ImportCheck>(`/api/projects/${projectId}/import`, form, { check: 1 }))
      } else {
        const result = await api.post<ImportDone | Proposed>(`/api/projects/${projectId}/import`, form)
        if (isProposed(result)) {
          setSent(true)
        } else {
          setDone(result)
        }
        await client.invalidateQueries()
      }
    } catch (e) {
      setError(messageOf(e))
      setChecked(null)
    } finally {
      setBusy(false)
    }
  }

  function submit(event: FormEvent) {
    event.preventDefault()
    void send(checked === null)
  }

  return (
    <Dialog title={propose ? 'Propose an import' : 'Import tickets'} onClose={onClose}>
      {sent ? (
        <div className="modal-body">
          <p className="notice" role="status">{SENT} Nothing is imported until a project owner approves it. <Link to="/me/proposals" onClick={onClose}>My proposals</Link></p>
          <div className="modal-actions">
            <button type="button" onClick={onClose} data-autofocus>Close</button>
          </div>
        </div>
      ) : done !== null ? (
        <div className="modal-body">
          <p className="notice" role="status">{done.notice}</p>
          {done.result.requirements_only !== true && (
            <dl className="import-summary">
              {RESULT_LABELS.filter(([k]) => k in done.result).map(([k, label]) => (
                <div key={k}><dt>{label}</dt><dd>{count(done.result[k])}</dd></div>
              ))}
            </dl>
          )}
          {typeof done.result.requirements === 'object' && done.result.requirements !== null && (
            <RequirementSummary counts={done.result.requirements as Record<string, unknown>} />
          )}
          <div className="modal-actions">
            <button type="button" onClick={onClose} data-autofocus>Close</button>
          </div>
        </div>
      ) : (
        <form className="modal-form" onSubmit={submit}>
          <div className="modal-body">
            {error !== '' && <p className="error" role="alert">{error}</p>}
            {checked !== null && <p className="notice" role="status">{checked.notice}</p>}
            {checked !== null && <RequirementSummary counts={checked.requirements as unknown as Record<string, unknown>} />}
            <label htmlFor="work_items">Work items or requirements file
              <input
                id="work_items"
                type="file"
                accept="application/json,.json"
                required
                onChange={(e) => { setFile(e.target.files?.[0] ?? null); setChecked(null); setError('') }}
              />
            </label>
            <p className="hint">
              A requirements file (an exported catalogue, with no work items) only adds and updates requirements: requirements already here that it does not name stay. Re-importing is safe. New items become to do. To do and Needs human items take the new text. In progress, in review, and done items stay as they are. A position you set on the board is kept. The full picture is on the <Link to={`/projects/${projectId}/requirements`} onClick={onClose}>requirements</Link> page.
            </p>
            {propose && <WhyField id="import-why" value={why} onChange={setWhy} />}
            <div className="modal-actions">
              <button type="button" className="ghost" onClick={onClose}>Cancel</button>
              {checked === null
                ? <button type="submit" disabled={busy || file === null}>Check</button>
                : <>
                    <button type="button" className="secondary" disabled={busy} onClick={() => void send(true)}>Check again</button>
                    <button type="submit" disabled={busy}>{propose ? 'Propose' : 'Import'}</button>
                  </>}
            </div>
          </div>
        </form>
      )}
    </Dialog>
  )
}
