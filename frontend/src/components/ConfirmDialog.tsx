// Asks before a destructive action. Cancel is focused first. If the action fails, the dialog stays open and shows why.

import { useState, type FormEvent, type ReactNode } from 'react'
import { messageOf } from '../api'
import { Dialog } from './Dialog'

interface ConfirmDialogProps {
  title: string
  confirmLabel: string
  onClose: () => void
  onConfirm: () => Promise<void>
  children: ReactNode
  confirmDisabled?: boolean
}

export function ConfirmDialog({
  title,
  confirmLabel,
  onClose,
  onConfirm,
  children,
  confirmDisabled = false,
}: ConfirmDialogProps) {
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')

  async function submit(event: FormEvent) {
    event.preventDefault()
    if (busy || confirmDisabled) {
      return
    }
    setBusy(true)
    setError('')
    try {
      await onConfirm()
      onClose()
    } catch (e) {
      setError(messageOf(e))
    } finally {
      setBusy(false)
    }
  }

  return (
    <Dialog title={title} onClose={onClose}>
      <form className="modal-form" onSubmit={(e) => void submit(e)}>
        <div className="modal-body">
          {error !== '' && <p className="error" role="alert">{error}</p>}
          {children}
          <div className="modal-actions">
            <button type="button" className="ghost" onClick={onClose} data-autofocus>Cancel</button>
            <button type="submit" className="danger" disabled={busy || confirmDisabled}>{confirmLabel}</button>
          </div>
        </div>
      </form>
    </Dialog>
  )
}

/** Reject a join request, with an optional reason. Admin and project settings use the same dialog. */
export function RejectJoinDialog({ login, projectName, onClose, onReject }: {
  login: string
  projectName: string
  onClose: () => void
  onReject: (reason: string) => Promise<void>
}) {
  const [reason, setReason] = useState('')
  const fieldId = 'reject-reason-' + login.replace(/[^A-Za-z0-9_-]/g, '-')

  return (
    <ConfirmDialog
      title={'Reject ' + login + '?'}
      confirmLabel="Reject"
      onClose={onClose}
      onConfirm={() => onReject(reason.trim())}
    >
      <p>
        <strong>{login}</strong>&apos;s request to join <strong>{projectName}</strong> will be declined.
        They can ask again later, unless the project is hidden.
      </p>
      <label htmlFor={fieldId}>
        Reason <span className="hint">optional, shown to them</span>
        <textarea
          id={fieldId}
          rows={3}
          maxLength={500}
          value={reason}
          onChange={(e) => setReason(e.target.value)}
        />
      </label>
    </ConfirmDialog>
  )
}
