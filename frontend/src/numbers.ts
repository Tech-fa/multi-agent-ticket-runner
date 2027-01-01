// How numbers of tokens, runs and tickets are written.

import type { UsageCoverage } from './types'

/** 2100000 -> "2.1M", 500000 -> "500k". The unit is picked after rounding: 999999 -> "1M", not "1000k". */
export function compactTokens(n: number): string {
  const one = (v: number) => v.toFixed(1).replace(/\.0$/, '')
  if (n < 1000) {
    return String(n)
  }
  const thousands = n < 10_000 ? one(n / 1000) : String(Math.round(n / 1000))
  if (Number(thousands) < 1000) {
    return thousands + 'k'
  }
  const millions = one(n / 1_000_000)
  return Number(millions) < 1000 ? millions + 'M' : one(n / 1_000_000_000) + 'B'
}

/** 1234567 -> "1,234,567" */
export function full(n: number): string {
  return n.toLocaleString('en-US')
}

/** No run has known tokens, and at least one should have: the total of 0 means nothing. */
export function notMeasured(n: UsageCoverage): boolean {
  return n.measured_runs === 0 && n.unmeasured_runs > 0
}

/** "1 job was not measured", "3 jobs were not measured" */
export function unmeasuredJobs(n: number): string {
  return full(n) + (n === 1 ? ' job was' : ' jobs were') + ' not measured'
}

/** A total of tokens that says what it leaves out: "1.5M", "1.5M (2 not measured)" or "Not measured". */
export function tokenTotal(n: UsageCoverage & { total: number }, write: (tokens: number) => string = compactTokens): string {
  if (notMeasured(n)) {
    return 'Not measured'
  }
  return write(n.total) + (n.unmeasured_runs > 0 ? ` (${full(n.unmeasured_runs)} not measured)` : '')
}
