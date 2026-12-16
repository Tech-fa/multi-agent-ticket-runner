import { useCallback, useState } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import { useFlash } from './flashContext'

/**
 * Runs an API change: shows its notice (or the given text) or its error, then refetches every query the
 * change can touch. Returns the result, or undefined when it failed.
 */
export function useRun() {
  const client = useQueryClient()
  const flash = useFlash()
  const [busy, setBusy] = useState(false)

  const run = useCallback(async <T,>(fn: () => Promise<T>, notice?: string): Promise<T | undefined> => {
    setBusy(true)
    try {
      const result = await fn()
      const said = result !== null && typeof result === 'object' ? (result as { notice?: unknown }).notice : undefined
      const text = notice ?? (typeof said === 'string' ? said : '')
      if (text !== '') {
        flash.showNotice(text)
      } else {
        flash.clear()
      }
      return result
    } catch (e) {
      flash.showError(e)
      return undefined
    } finally {
      setBusy(false)
      await client.invalidateQueries()
    }
  }, [client, flash])

  return { run, busy }
}
