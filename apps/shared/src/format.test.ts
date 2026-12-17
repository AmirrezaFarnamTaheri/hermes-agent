import { describe, expect, it } from 'vitest'

import { compactNumber, formatCost } from './format'

describe('formatCost', () => {
  it.each([
    [undefined, '—'],
    [null, '—'],
    [NaN, '—'],
    [0, '$0'],
    [0.000001, '<$0.0001'],
    [0.0001, '$0.0001'],
    [0.0032, '$0.0032'],
    [0.125, '$0.125'],
    [1, '$1.00']
  ])('displays %s as %s', (value, expected) => {
    expect(formatCost(value)).toBe(expected)
  })
})

describe('compactNumber', () => {
  it.each([
    [0, '0'],
    [999, '999'],
    [1000, '1k'],
    [1500, '1.5k'],
    [128_000, '128k'],
    // Promotion guard: a value that would round to "1000k" promotes to M.
    [999_949, '999.9k'],
    [999_999, '1M'],
    [1_000_000, '1M'],
    [1_500_000, '1.5M'],
    // `M` is the declared top rung (see format.ts): no `B`, so billions stay in M.
    [1_000_000_000, '1000M']
  ])('%d → %s', (value, expected) => {
    expect(compactNumber(value)).toBe(expected)
  })

  it('never emits a unit-boundary artifact like "1000k" or "1000"', () => {
    for (const value of [999.5, 999.9, 999_950, 999_999.4]) {
      expect(compactNumber(value)).not.toMatch(/^1000(\.\d)?k?$/)
    }
  })
})
