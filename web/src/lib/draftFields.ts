import type { TFunction } from 'i18next'
import { useTranslation } from 'react-i18next'
import { currentLanguage } from '../i18n'
import type { McpChange } from './api'
import { masked, useHideAmounts } from './hideAmounts'

export const FIELDS = ['amount', 'amount_received', 'date', 'account', 'to_account', 'category', 'payee', 'note', 'name', 'kind', 'currency', 'balance']
const AMOUNTS = ['amount', 'amount_received', 'balance']

// A drafted field's value, as written by the server, for this user's language.
export function useDraftValue() {
  const { t } = useTranslation()
  const lang = currentLanguage()
  const { hidden } = useHideAmounts()
  return (field: string, v?: string) => {
    if (!v) return '—'
    if (field === 'type') return t(`txn.types.${v}`)
    if (field === 'kind') return t(`accounts.kinds.${v}`)
    if (field === 'date') return new Intl.DateTimeFormat(lang === 'vi' ? 'vi-VN' : 'en-GB', { day: 'numeric', month: 'short', year: 'numeric', timeZone: 'UTC' }).format(new Date(v))
    if (!AMOUNTS.includes(field)) return v
    // The server writes 1,234.50.
    const amount = lang === 'vi' ? v.replace(/[.,]/g, (c) => (c === ',' ? '.' : ',')) : v
    return hidden ? masked(amount) : amount
  }
}

export type Shows = Record<string, string | undefined>

export function newCategory(t: TFunction, { name, under }: Shows) {
  return t(under ? 'assistant.newCategoryUnder' : 'assistant.newCategory', { name, under })
}

// What a waiting change is about. A loan's new person and a new account's opening balance are told by the other step.
export function readChange(change: McpChange) {
  const steps = change.steps.map((s, i) => {
    const edit = 'now' in s && s.now ? s : null
    return { now: (edit ? edit.now : s) as Shows, was: (edit?.was ?? null) as Shows | null, record: change.records[i] }
  })
  const main = steps.find((s) => s.now.lending) ?? steps.find((s) => s.record.type !== 'category') ?? steps[0]
  const { was, record } = main
  // The day a new account's balance is dated, which only its own step has.
  const opened = record.type === 'account' && !was ? steps[1]?.now.date : undefined
  const now: Shows = opened ? { ...main.now, date: opened } : main.now
  const person = steps.find((s) => s !== main && s.record.type === 'contact')?.now.name
  const title = now.lending ? `waiting.lending.${now.lending}`
    : `waiting.${was ? 'edit' : 'new'}.${record.type === 'transaction' ? (was ?? now).type : record.type}`
  const category = steps.find((s) => s.record.type === 'category')?.now
  return { now, was, record, person, category, title }
}
