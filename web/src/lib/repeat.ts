import { useTranslation } from 'react-i18next'
import type { RecurringMode, RecurringUnit } from './api'

export type RepeatChoice = 'never' | 'week' | 'month' | 'year' | 'custom'
export type RepeatForm = { choice: RepeatChoice; every: string; unit: RecurringUnit; mode: RecurringMode; endsOn: string }

export const noRepeat: RepeatForm = { choice: 'never', every: '1', unit: 'month', mode: 'auto', endsOn: '' }
export const repeatChoices: RepeatChoice[] = ['never', 'week', 'month', 'year', 'custom']

export function repeatSchedule(r: RepeatForm): { every: number; unit: RecurringUnit } | null {
  if (r.choice === 'never') return null
  if (r.choice !== 'custom') return { every: 1, unit: r.choice }
  const every = /^\d+$/.test(r.every) ? Number(r.every) : 0
  return every >= 1 && every <= 366 ? { every, unit: r.unit } : null
}

export function repeatReady(r: RepeatForm, date: string, badEnd: boolean): boolean {
  if (r.choice === 'never') return true
  return repeatSchedule(r) !== null && !badEnd && (!r.endsOn || r.endsOn >= date)
}

export function useRepeatLabel() {
  const { t } = useTranslation()
  return (r: RepeatForm) => {
    const s = repeatSchedule(r)
    if (!s) return t(r.choice === 'never' ? 'txn.repeatNever' : 'txn.repeatCustom')
    return r.choice === 'custom' ? t(`recurring.everyN.${s.unit}`, { n: s.every }) : t(`recurring.every.${s.unit}`)
  }
}
