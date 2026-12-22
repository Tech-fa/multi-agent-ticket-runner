import { useState, type FormEvent } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import { api, messageOf } from '../api'
import { Dialog } from '../components/Dialog'
import { WhyField } from '../components/WhyField'
import { useFlash } from '../flashContext'
import { SENT, isProposed, withReason } from '../proposing'

interface EpicDialogProps {
  projectId: number
  propose?: boolean
  onClose: (createdId?: string) => void
}

export function EpicDialog({ projectId, propose = false, onClose }: EpicDialogProps) {
  const [id, setId] = useState('')
  const [name, setName] = useState('')
  const [description, setDescription] = useState('')
  const [why, setWhy] = useState('')
  const [error, setError] = useState('')
  const [saving, setSaving] = useState(false)
  const flash = useFlash()
  const client = useQueryClient()

  async function submit(event: FormEvent) {
    event.preventDefault()
    setSaving(true)
    setError('')
    const payload = { id: id.trim(), name: name.trim(), description: description.trim() }
    const body = propose ? withReason(payload, why) : payload
    try {
      const result = await api.post<{ id: string; notice: string }>(`/api/projects/${projectId}/epics`, body)
      if (isProposed(result)) {
        flash.showNotice(SENT)
        await client.invalidateQueries()
        onClose()
        return
      }
      flash.showNotice(result.notice)
      await client.invalidateQueries()
      onClose(result.id)
    } catch (e) {
      setError(messageOf(e))
    } finally {
      setSaving(false)
    }
  }

  return (
    <Dialog title={propose ? 'Propose an epic' : 'Add epic'} onClose={() => onClose()}>
      <form className="modal-form" onSubmit={(e) => void submit(e)}>
        <div className="modal-body">
          {error !== '' && <p className="error" role="alert">{error}</p>}
          <label htmlFor="epic-id">Id
            <input id="epic-id" maxLength={20} placeholder="E01 (leave blank for the next free id)" value={id} onChange={(e) => setId(e.target.value)} />
          </label>
          <label htmlFor="epic-name">Name
            <input id="epic-name" maxLength={250} required autoFocus value={name} onChange={(e) => setName(e.target.value)} />
          </label>
          <label htmlFor="epic-description">Description
            <textarea id="epic-description" rows={3} maxLength={8000} value={description} onChange={(e) => setDescription(e.target.value)} />
          </label>
          <p className="hint">Tickets can be linked to this epic from the ticket form. Epics group the board; they do not change run order.</p>
          {propose && <WhyField id="epic-why-proposal" value={why} onChange={setWhy} />}
          <div className="modal-actions">
            <button type="button" className="ghost" onClick={() => onClose()}>Cancel</button>
            <button type="submit" disabled={saving}>{propose ? 'Propose' : 'Add epic'}</button>
          </div>
        </div>
      </form>
    </Dialog>
  )
}