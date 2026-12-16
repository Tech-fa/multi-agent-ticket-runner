// The notice or error a page shows after an action (the PHP pages flashed them through the session).

import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from 'react'
import { useLocation } from 'react-router-dom'
import { messageOf } from './api'
import { FlashContext, useFlash } from './flashContext'

export function FlashProvider({ children }: { children: ReactNode }) {
  const [notice, setNotice] = useState('')
  const [error, setError] = useState('')
  const location = useLocation()
  const setAt = useRef(0)

  // A new page starts clean, unless the flash was set just before navigating there.
  useEffect(() => {
    if (Date.now() - setAt.current < 1500) {
      return
    }
    setNotice('')
    setError('')
  }, [location.pathname])

  const showNotice = useCallback((text: string) => {
    setAt.current = Date.now()
    setError('')
    setNotice(text)
  }, [])
  const showError = useCallback((err: unknown) => {
    setAt.current = Date.now()
    setNotice('')
    setError(messageOf(err))
  }, [])
  const clear = useCallback(() => {
    setNotice('')
    setError('')
  }, [])

  const value = useMemo(() => ({ notice, error, showNotice, showError, clear }), [notice, error, showNotice, showError, clear])
  return <FlashContext.Provider value={value}>{children}</FlashContext.Provider>
}

export function FlashMessages() {
  const { notice, error } = useFlash()
  return (
    <>
      {error !== '' && <p className="banner" role="alert">{error}</p>}
      {notice !== '' && <p className="notice" role="status">{notice}</p>}
    </>
  )
}
