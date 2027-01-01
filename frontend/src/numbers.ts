// How numbers of tokens, runs and tickets are written.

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
