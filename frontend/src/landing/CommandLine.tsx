import { useEffect, useRef, useState } from 'react'

export function CommandLine({ command }: { command: string }) {
  const [state, setState] = useState<'idle' | 'copied' | 'failed'>('idle')
  const timer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined)

  useEffect(() => () => clearTimeout(timer.current), [])

  async function copy() {
    try {
      await navigator.clipboard.writeText(command)
      setState('copied')
    } catch {
      setState('failed')
    }
    clearTimeout(timer.current)
    timer.current = setTimeout(() => setState('idle'), 2000)
  }

  const label = state === 'copied' ? 'Copied' : state === 'failed' ? 'Select it' : 'Copy'

  return (
    <div className="command">
      <code>{command}</code>
      <button type="button" aria-label={'Copy: ' + command} onClick={() => void copy()}>
        <span aria-live="polite">{label}</span>
      </button>
    </div>
  )
}
