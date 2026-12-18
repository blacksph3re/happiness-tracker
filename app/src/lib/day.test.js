import { afterEach, describe, expect, it, vi } from 'vitest'

import { dayLabel, momentLabel, rollClock, streak } from './day.js'

describe('streak', () => {
  it('counts consecutive days ending today', () => {
    expect(streak(['2026-06-13', '2026-06-14', '2026-06-15'], '2026-06-15')).toBe(3)
  })

  it('survives a today that has not been answered yet', () => {
    // The one that decides whether this is worth showing at all. A count that
    // required today would read zero every morning until the questions were
    // answered, which is exactly when somebody looks at it.
    expect(streak(['2026-06-13', '2026-06-14'], '2026-06-15')).toBe(2)
  })

  it('is zero once neither today nor yesterday was answered', () => {
    expect(streak(['2026-06-12', '2026-06-13'], '2026-06-15')).toBe(0)
  })

  it('stops at the first missing day rather than counting the whole history', () => {
    const days = ['2026-06-10', '2026-06-11', '2026-06-14', '2026-06-15']
    expect(streak(days, '2026-06-15')).toBe(2)
  })

  it('counts a day once however many questions it holds', () => {
    const days = ['2026-06-15', '2026-06-15', '2026-06-15', '2026-06-14']
    expect(streak(days, '2026-06-15')).toBe(2)
  })

  it('crosses a month boundary', () => {
    expect(streak(['2026-05-31', '2026-06-01'], '2026-06-01')).toBe(2)
  })

  it('crosses a leap day', () => {
    // 2024 has a 29 February and 2100 will not, which is the rule "every fourth
    // year" gets wrong. Both go through `Date`, so neither needs handling here
    // — this is what says so.
    expect(streak(['2024-02-28', '2024-02-29', '2024-03-01'], '2024-03-01')).toBe(3)
    expect(streak(['2100-02-28', '2100-03-01'], '2100-03-01')).toBe(2)
  })

  it('is zero when nothing has ever been answered', () => {
    expect(streak([], '2026-06-15')).toBe(0)
  })
})

describe('dayLabel', () => {
  afterEach(() => vi.useRealTimers())

  /** The same label with the browser's own formatter, so the test is locale-proof. */
  const expected = (key, withYear) => {
    const [year, month, day] = key.split('-').map(Number)
    return new Date(year, month - 1, day).toLocaleDateString(undefined, {
      weekday: 'short',
      day: 'numeric',
      month: 'short',
      ...(withYear ? { year: 'numeric' } : {}),
    })
  }

  it('names no year for a day in the current one, at either end of it', () => {
    vi.useFakeTimers()
    vi.setSystemTime(new Date(2026, 11, 31, 23, 30))
    expect(dayLabel('2026-01-01')).toBe(expected('2026-01-01', false))
    expect(dayLabel('2026-12-31')).toBe(expected('2026-12-31', false))
    expect(dayLabel('2026-12-31')).not.toContain('2026')
  })

  it('names the year for a day either side of the boundary', () => {
    vi.useFakeTimers()
    vi.setSystemTime(new Date(2026, 11, 31, 23, 30))
    expect(dayLabel('2027-01-01')).toBe(expected('2027-01-01', true))
    expect(dayLabel('2025-12-31')).toBe(expected('2025-12-31', true))
    expect(dayLabel('2027-01-01')).toContain('2027')
  })

  it('follows the clock across midnight into the new year', () => {
    vi.useFakeTimers()
    vi.setSystemTime(new Date(2027, 0, 1, 0, 30))
    expect(dayLabel('2027-01-01')).not.toContain('2027')
    expect(dayLabel('2026-12-31')).toContain('2026')
  })

  it('still names the year on request for a day in the current one', () => {
    vi.useFakeTimers()
    vi.setSystemTime(new Date(2026, 5, 15, 12))
    expect(dayLabel('2026-06-15', { withYear: true })).toBe(expected('2026-06-15', true))
  })
})

describe('rollClock', () => {
  it('moves the time within a day and leaves the day alone', () => {
    expect(rollClock('2026-01-02', '09:00', 5)).toEqual({ day: '2026-01-02', clock: '09:05' })
    expect(rollClock('2026-01-02', '09:00', -60)).toEqual({ day: '2026-01-02', clock: '08:00' })
  })

  it('carries the day back when the time rolls back past midnight', () => {
    // The reported case: a session left ending at 00:00 on the second, meant
    // to end at 23:00 on the first.
    expect(rollClock('2026-01-02', '00:00', -5)).toEqual({ day: '2026-01-01', clock: '23:55' })
    expect(rollClock('2026-01-02', '00:00', -60)).toEqual({ day: '2026-01-01', clock: '23:00' })
  })

  it('carries the day forward when the time rolls on past midnight', () => {
    expect(rollClock('2026-01-01', '23:55', 5)).toEqual({ day: '2026-01-02', clock: '00:00' })
  })

  it('carries across a month and a year', () => {
    expect(rollClock('2026-01-01', '00:02', -5)).toEqual({ day: '2025-12-31', clock: '23:57' })
    expect(rollClock('2028-02-28', '23:30', 60)).toEqual({ day: '2028-02-29', clock: '00:30' })
  })
})

describe('momentLabel', () => {
  /** A date the way the browser's own formatter writes it, so the test is locale-proof. */
  const date = (year, month, day, withYear) =>
    new Date(year, month - 1, day).toLocaleDateString(undefined, {
      day: 'numeric',
      month: 'short',
      ...(withYear ? { year: 'numeric' } : {}),
    })

  // Instants are UTC, as the API sends them; vitest runs in Europe/Berlin.
  it('says today and yesterday by the local day, with the time when asked', () => {
    expect(momentLabel('2026-12-18T20:40:00', '2026-12-18', { clock: true })).toBe('today 21:40')
    expect(momentLabel('2026-12-17T20:40:00', '2026-12-18', { clock: true })).toBe(
      'yesterday 21:40'
    )
    expect(momentLabel('2026-12-18T08:05:00', '2026-12-18')).toBe('today')
  })

  it('reads the day where the device is, not in UTC', () => {
    // 23:30 UTC on the 17th is half past midnight on the 18th in Berlin.
    expect(momentLabel('2026-12-17T23:30:00', '2026-12-18', { clock: true })).toBe('today 00:30')
  })

  it('gives an older day as a date, and a day in another year with its year', () => {
    expect(momentLabel('2026-11-09T10:00:00', '2026-12-18', { clock: true })).toBe(
      date(2026, 11, 9, false)
    )
    expect(momentLabel('2025-07-02T10:00:00', '2026-12-18')).toBe(date(2025, 7, 2, true))
  })

  it('takes the year from the day it is given, not from the clock', () => {
    // A page left open over New Year passes the new day in; the old year is now
    // another year.
    expect(momentLabel('2026-12-30T10:00:00', '2027-01-02')).toBe(date(2026, 12, 30, true))
  })
})
