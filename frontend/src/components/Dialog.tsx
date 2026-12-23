// A modal <dialog> (board.js): opened with showModal while mounted, closed by Escape, the × button or a
// click on the backdrop.

import { useEffect, useId, useRef, type MouseEvent, type ReactNode } from 'react'

interface DialogProps {
  title: string
  onClose: () => void
  children: ReactNode
  wide?: boolean
  className?: string
}

export function Dialog({ title, onClose, children, wide = false, className = '' }: DialogProps) {
  const ref = useRef<HTMLDialogElement>(null)
  const closeRef = useRef(onClose)
  useEffect(() => {
    closeRef.current = onClose
  }, [onClose])
  const titleId = useId()

  useEffect(() => {
    const dialog = ref.current
    if (dialog === null) {
      return
    }
    if (!dialog.open) {
      dialog.showModal()
    }
    const field = dialog.querySelector<HTMLElement>('[data-autofocus]')
      ?? dialog.querySelector<HTMLElement>("input:not([type='hidden']):not([type='file']), textarea")
    field?.focus()
    const onCancel = (event: Event) => {
      event.preventDefault()
      closeRef.current()
    }
    dialog.addEventListener('cancel', onCancel)
    return () => {
      dialog.removeEventListener('cancel', onCancel)
      if (dialog.open) {
        dialog.close()
      }
    }
  }, [])

  function onClick(event: MouseEvent<HTMLDialogElement>) {
    if (event.target !== ref.current) {
      return
    }
    const rect = ref.current.getBoundingClientRect()
    const outside = event.clientX < rect.left || event.clientX > rect.right || event.clientY < rect.top || event.clientY > rect.bottom
    if (outside) {
      onClose()
    }
  }

  return (
    <dialog ref={ref} className={[wide ? 'modal modal-wide' : 'modal', className].filter(Boolean).join(' ')} aria-labelledby={titleId} onClick={onClick}>
      <div className="modal-head">
        <h2 id={titleId}>{title}</h2>
        <button type="button" className="icon" aria-label="Close" onClick={onClose}>×</button>
      </div>
      {children}
    </dialog>
  )
}
