import { createContext, useContext } from 'react'

export interface FlashState {
  notice: string
  error: string
  showNotice: (text: string) => void
  showError: (error: unknown) => void
  clear: () => void
}

export const FlashContext = createContext<FlashState | null>(null)

export function useFlash(): FlashState {
  const ctx = useContext(FlashContext)
  if (ctx === null) {
    throw new Error('useFlash outside FlashProvider')
  }
  return ctx
}
