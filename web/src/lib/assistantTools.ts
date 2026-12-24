import type { TFunction } from 'i18next'
import type { AssistantTool } from './api'

function period(from: unknown, to: unknown, lang: string) {
  if (typeof from !== 'string' || typeof to !== 'string') return [from, to].filter((v) => typeof v === 'string').join(' – ')
  const [a, b] = [new Date(from), new Date(to)]
  if (Number.isNaN(a.getTime()) || Number.isNaN(b.getTime()) || a > b) return `${from} – ${to}`
  const month = from.slice(0, 7) === to.slice(0, 7) && a.getUTCDate() === 1 && new Date(b.getTime() + 864e5).getUTCDate() === 1
  const format = new Intl.DateTimeFormat(lang, month ? { month: 'long', year: 'numeric', timeZone: 'UTC' } : { dateStyle: 'medium', timeZone: 'UTC' })
  return month ? format.format(a) : format.formatRange(a, b)
}

const READS = ['totals', 'monthly', 'spending', 'transactions', 'accounts', 'budgets', 'upcoming', 'people', 'loans', 'card_installments']

/** What an answer read, as one line a tool; null for a tool that only prepares a draft. */
export function readLabel({ name, arguments: args }: AssistantTool, t: TFunction, lang: string): string | null {
  if (!READS.includes(name)) return null
  const what = t(`assistant.read.${name === 'spending' && args.by === 'payee' ? 'payees' : name}`)
  const extra = [period(args.from, args.to, lang), args.category, args.account, args.search].filter((v) => typeof v === 'string' && v)
  return [what, ...extra].join(', ')
}
