// Shared pieces for proposals: a member's write is sent for an owner's approval instead of applied.

import type { Proposed } from './types'

export const SENT = 'Sent for approval.'

/** True when a write came back as a proposal (202) rather than applied. */
export function isProposed(result: unknown): result is Proposed {
  return result !== null && typeof result === 'object' && 'proposal' in result
}

/** The body with the optional reason added: a JSON object, or a FormData (multipart). */
export function withReason<T>(body: T, why: string): T {
  const reason = why.trim()
  if (reason === '') {
    return body
  }
  if (body instanceof FormData) {
    body.append('reason', reason)
    return body
  }
  return { ...(body as object), reason } as T
}

/** "3 minutes ago", "2 days ago". */
export function age(iso: string): string {
  const then = Date.parse(iso)
  if (Number.isNaN(then)) {
    return ''
  }
  const seconds = Math.max(0, Math.round((Date.now() - then) / 1000))
  const steps: [number, string][] = [[86400, 'day'], [3600, 'hour'], [60, 'minute']]
  for (const [size, unit] of steps) {
    if (seconds >= size) {
      const n = Math.floor(seconds / size)
      return n + ' ' + unit + (n === 1 ? '' : 's') + ' ago'
    }
  }
  return 'just now'
}

/** Full local date and time, for the hover title of a relative age. */
export function fullWhen(iso: string): string {
  const then = Date.parse(iso)
  if (Number.isNaN(then)) {
    return iso
  }
  return new Date(then).toLocaleString()
}
