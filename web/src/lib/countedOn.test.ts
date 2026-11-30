import { describe, expect, it } from 'vitest'
import { monthAfter } from './countedOn'

describe('the month a transaction can be counted in', () => {
  it('is the first day of the month after its date, crossing years', () => {
    expect(monthAfter('2026-11-30')).toBe('2026-12-01')
    expect(monthAfter('2026-01-01')).toBe('2026-02-01')
    expect(monthAfter('2026-12-31')).toBe('2027-01-01')
  })
})
