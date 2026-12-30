// How numbers of tokens, runs and tickets are written.

/** 2100000 -> "2.1M", 500000 -> "500k" */
export function compactTokens(n: number): string {
  const one = (v: number) => v.toFixed(1).replace(/\.0$/, '')
  if (n >= 1_000_000_000) {
    return one(n / 1_000_000_000) + 'B'
  }
  if (n >= 1_000_000) {
    return one(n / 1_000_000) + 'M'
  }
  return n >= 1000 ? (n >= 10_000 ? Math.round(n / 1000) : one(n / 1000)) + 'k' : String(n)
}

/** 1234567 -> "1,234,567" */
export function full(n: number): string {
  return n.toLocaleString('en-US')
}
