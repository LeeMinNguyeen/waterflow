import { useTranslation } from 'react-i18next'
import { currentLanguage } from '../i18n'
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
