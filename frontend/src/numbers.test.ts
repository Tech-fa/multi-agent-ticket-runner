import { describe, expect, it } from 'vitest'
import { compactTokens } from './numbers'

describe('compactTokens', () => {
  it.each([
    [999, '999'],
    [1000, '1k'],
    [1500, '1.5k'],
    [9960, '10k'],
    [182_000, '182k'],
    [2_100_000, '2.1M'],
    [3_200_000_000, '3.2B'],
  ])('writes %i as %s', (n, shown) => {
    expect(compactTokens(n)).toBe(shown)
  })

  it.each([
    [999_499, '999k'],
    [999_500, '1M'],
    [999_999, '1M'],
    [999_949_999, '999.9M'],
    [999_950_000, '1B'],
    [999_960_000, '1B'],
  ])('picks the unit of %i after rounding: %s', (n, shown) => {
    expect(compactTokens(n)).toBe(shown)
  })
})
