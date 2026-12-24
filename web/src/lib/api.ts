import { session } from '../auth/session'

// An error from the API. `code` is what the API sent as `detail` (for example
// not_signed_in or owner_required), which the screens translate.
export class ApiError extends Error {
  readonly status: number
  readonly code: string

  constructor(status: number, code: string) {
    super(code)
    this.status = status
    this.code = code
  }
}

async function fail(res: Response): Promise<never> {
  const body = await res.json().catch(() => null)
  const code = typeof body?.detail === 'string' ? body.detail : 'unexpected_error'
  // The session ended (expired, signed out elsewhere, account disabled): back to sign-in.
  if (res.status === 401 && code === 'not_signed_in' && session.token()) session.set(null)
  throw new ApiError(res.status, code)
}

// No answer at all (offline, or the server restarting during an update):
// server_unreachable, which the screens say plainly instead of a generic error.
async function reach(path: string, init: RequestInit): Promise<Response> {
  try {
    return await fetch(path, init)
  } catch {
    throw new ApiError(0, 'server_unreachable')
  }
}

function authHeaders(init?: HeadersInit): Headers {
  const headers = new Headers(init)
  const token = session.token()
  if (token) headers.set('Authorization', `Bearer ${token}`)
  return headers
}

export async function api<T>(path: string, init: RequestInit = {}): Promise<T> {
  const headers = authHeaders(init.headers)
  if (init.body && !(init.body instanceof FormData) && !headers.has('Content-Type')) headers.set('Content-Type', 'application/json')

  const res = await reach(path, { ...init, headers })
  if (!res.ok) await fail(res)
  const text = await res.text() // 202 and 204 come with no body
  return (text ? JSON.parse(text) : undefined) as T
}

// A file from the API (the data export): saved by the browser under the name it sends.
// With a body, a POST: the server asks for the password again before some downloads.
export async function download(path: string, body?: unknown): Promise<void> {
  const res = await reach(path, body === undefined ? { headers: authHeaders() }
    : { method: 'POST', headers: authHeaders({ 'Content-Type': 'application/json' }), body: JSON.stringify(body) })
  if (!res.ok) await fail(res)
  const name = /filename="([^"]+)"/.exec(res.headers.get('Content-Disposition') ?? '')?.[1] ?? 'export.zip'
  const url = URL.createObjectURL(await res.blob())
  const a = Object.assign(document.createElement('a'), { href: url, download: name })
  document.body.appendChild(a)
  a.click()
  a.remove()
  // Revoked at once, some browsers (Safari, older Firefox) cancel the download they just started.
  setTimeout(() => URL.revokeObjectURL(url), 60_000)
}

export type AccountStatus = { deletion_requested_at: string | null; deletes_on: string | null }

export const send = <T>(method: string, path: string, body?: unknown) =>
  api<T>(path, { method, body: body === undefined ? undefined : JSON.stringify(body) })

// Filled into a new transaction from the user's own recent ones (GET .../transactions/suggest).
export type Suggestion = { account_id: string; category_id: string | null; payee: string | null }
export type Payee = { payee: string; count: number; account_id: string; category_id: string | null }
export type Usual = { account_id: string; category_id: string | null; payee: string | null; amount: number; count: number; last_on: string }

// Files and fields as multipart/form-data; the browser sets the boundary.
export const upload = <T>(path: string, form: FormData) => api<T>(path, { method: 'POST', body: form })

export type RestoreStatus = { status: 'requested' | 'running' | 'done' | 'failed'; at: string; detail: string | null }

export type Language = 'vi' | 'en'

export type Profile = {
  username: string
  display_name: string | null
  timezone: string
  language: Language
  created_at: string
  deletion_requested_at: string | null
  is_admin: boolean
  idle_sign_out_minutes: number | null // without activity before sign-out, on every device; null: never
}

export type Me = { id: string; profile: Profile }

// GET /v1/instance, before anyone signs in.
export type Instance = {
  name: string; server_version: string; api_version: number; signup: 'invite' | 'open'; setup_needed: boolean
  account_purge: 'on' | 'off'; usage_stats?: 'on' | 'off'
}
export type Token = { token: string }
export type SignedIn = Token & { device_token: string | null }
// The browser and system that signed in, never the token.
export type DeviceSession = { id: string; device: string | null; created_at: string; last_used_at: string; current: boolean }

export type Currency = { code: string; minor_unit: number; name: string }

export type Role = 'owner' | 'editor' | 'viewer'
export type Book = {
  id: string
  name: string
  base_currency: string
  timezone: string
  role: Role
  archived_at: string | null
  version: number
}

// A book's member; `name` is a username or "Deleted user" (lib/people.ts).
export type Member = { user_id: string; name: string; display_name: string | null; role: Role; pending: boolean; me: boolean }
// An invite to someone else's book that I haven't answered.
export type BookInvite = { book_id: string; book_name: string; role: Role; invited_by: string; invited_at: string }

export const accountKinds = [
  'cash', 'checking', 'savings', 'investment', 'credit_card', 'loan', 'lent', 'other_asset', 'other_liability',
] as const
// 'person': a person's own account, which comes with the person (People), not one of the kinds to add.
export type AccountKind = (typeof accountKinds)[number] | 'person'
// Liabilities have negative balances: what's owed is entered as a positive amount.
export const liabilityKinds: readonly AccountKind[] = ['credit_card', 'loan', 'other_liability']
// Which kinds have card or account numbers, an interest rate, the credit card
// fields. A note goes on any account.
export const last4Kinds: readonly AccountKind[] = ['checking', 'savings', 'investment', 'credit_card', 'loan']
export const interestKinds: readonly AccountKind[] = ['savings', 'credit_card', 'loan', 'lent']

// Amounts are positive; dates are the book's.
export type Bill = {
  kind: 'card' | 'loan'
  period_start: string // card: the statement's first day; loan: the day after the previous payment day
  period_end: string // card: the statement date; loan: the payment day
  due_on: string
  amount: number // what the bill asks for
  paid: number // money in since the period started
  remaining: number
  owed_now: number
  interest: number // loan: the month's interest, to record as an expense (0 once recorded)
  interest_transaction_id: string | null
  fee: number // loan: the installment fee added to this payment (0 once charged)
  fee_transaction_id: string | null
  pay_from: string | null // the account the last payment came from
  installments?: BillInstallment[] // card: this statement's installments
  fees?: { plan_id: string; transaction_id: string; payee: string | null; amount: number }[] // card: installment fees to record with the payment
  limit_used?: number | null // card: owed now, less what plans that don't count toward the limit haven't billed
  statement_open?: boolean // card: the next statement so far
}

export type BillInstallment = { plan_id: string; transaction_id: string; payee: string | null; number: number; months: number; amount: number }

// A credit card purchase paid in installments (backend/app/domain/bills.py works out the bills).
export type InstallmentPlan = {
  id: string
  account_id: string
  transaction_id: string
  payee: string | null
  occurred_on: string
  amount: number // the purchase, positive
  months: number
  converted_on: string
  first_statement: string // its month's statement bills the first installment
  fee: number
  fee_split: boolean // false: the whole fee on the first installment's bill
  counts_toward_limit: boolean
  ended_on: string | null
  version: number
  installment: number
  billed: number
  left_to_bill: number
}

export type AiMarked = { ai_added_for?: string | null; ai_edited_for?: string | null }

export type AiProvider = { id: string; name: string; base_url: string; model: string; models: string[]; server_key: { has_key: boolean; usable: boolean } | null }
export type AiChoice = { provider_id: string; model: string; own_key: boolean }
export type AiOwnKey = { provider_id: string; usable: boolean; saved_at: string; models?: string[] }
export type AssistantModel = { provider_id: string; provider: string; model: string; own_key: boolean }
export type Ai = {
  providers: AiProvider[]
  server: { provider_id: string; has_key: boolean; usable: boolean; monthly_limit: number } | null
  own_key: AiOwnKey | null
  own_keys: AiOwnKey[]
  own_keys_allowed: boolean
  default: { provider_id: string; model: string } | null
  choice: AiChoice | null
  monthly_limit: number
}

export type AssistantStatus = {
  on: boolean; key: 'server' | 'own' | null; questions_used: number; monthly_limit: number; auto_save: boolean
  models: AssistantModel[]; default: AssistantModel | null
}
export type AssistantChat = { id: string; title: string; shared: boolean; mine: boolean; author: string; last_message_at: string; provider_id: string | null; model: string | null; own_key: boolean | null }
export type AssistantTool = { name: string; arguments: Record<string, unknown> }
export type AssistantShows = Record<string, string | undefined> & { was?: never; now?: never }
export type AssistantStep = AssistantShows | { was: Record<string, string | undefined>; now: Record<string, string | undefined> }
export type AssistantDraft = {
  id: string
  saved_at: string | null
  auto: boolean
  steps: AssistantStep[]
  records: { type: 'transaction' | 'account' | 'contact' | 'category'; id: string; gone: boolean }[]
}
export type AssistantMessage = {
  id: string; role: 'user' | 'assistant'; content: string; tools: AssistantTool[]; error: string | null; created_at: string
  drafts: AssistantDraft[]
}
export type AssistantEvent =
  | { type: 'text'; text: string }
  | ({ type: 'tool' } & AssistantTool)
  | { type: 'draft'; saved: boolean }
  | { type: 'model' }
  | { type: 'done' }
  | { type: 'error'; code: string }

// Server-sent events from a POST, which EventSource can't make.
export async function stream(path: string, body: unknown, on: (event: AssistantEvent) => void, onOpen: () => void): Promise<void> {
  const res = await reach(path, { method: 'POST', headers: authHeaders({ 'Content-Type': 'application/json' }), body: JSON.stringify(body) })
  if (!res.ok) await fail(res)
  onOpen()
  const reader = res.body!.getReader()
  const decoder = new TextDecoder()
  let rest = ''
  for (;;) {
    const { done, value } = await reader.read().catch(() => { throw new ApiError(0, 'server_unreachable') })
    if (done) return
    const lines = (rest + decoder.decode(value, { stream: true })).split('\n')
    rest = lines.pop()!
    for (const line of lines) if (line.startsWith('data: ')) on(JSON.parse(line.slice(6)) as AssistantEvent)
  }
}

export type Account = AiMarked & {
  id: string
  name: string
  kind: AccountKind
  currency: string
  last4: string | null
  in_net_worth: boolean
  contact_id: string | null
  note: string | null
  credit_limit: number | null
  annual_fee: number | null
  statement_day: number | null // day of the month
  payment_due_day: number | null // a credit card's repayment day, a loan's payment day
  installment: number | null // loans: the monthly payment
  installment_fee: number | null // loans: a one-off fee, with the first payment
  interest_rate_bp: number | null // hundredths of a percent a year: 5.5 % = 550
  archived_at: string | null
  version: number
  balance: number
  converted_balance?: number | null // in the book's currency at today's rate; null without a rate
  pinned?: boolean // on this user's Overview
}

export type CategoryKind = 'expense' | 'income' | 'transfer'
export type Category = {
  id: string
  parent_id: string | null
  name: string
  kind: CategoryKind
  color: string | null
  archived_at: string | null
  version: number
}

export const txnTypes = ['expense', 'income', 'transfer', 'refund', 'adjustment', 'opening_balance'] as const
export type TxnType = (typeof txnTypes)[number]
// What each type's category must be (null = no category). Refunds reduce an
// expense category's spending.
export const categoryKindFor: Record<TxnType, CategoryKind | null> = {
  expense: 'expense',
  refund: 'expense',
  income: 'income',
  transfer: 'transfer',
  adjustment: null,
  opening_balance: null,
}

export type Entry = { account_id: string; amount: number; currency?: string }
export type Transaction = AiMarked & {
  id: string
  type: TxnType
  occurred_on: string
  occurred_time: string // HH:MM:SS
  counted_on?: string | null
  posted_on?: string | null // a card purchase billed on the next statement: that statement's first day
  category_id: string | null
  payee: string | null
  note: string | null
  entries: Entry[]
  version: number
  created_at: string
  modified_at: string
  created_by: string | null
  modified_by: string | null
  running_balance: number | null
  balances_after?: { account_id: string; balance: number }[] | null
  recurring_id?: string | null
  due_on?: string | null
}
export type TxnPage = { items: Transaction[]; next: string | null }

export type HistoryEntry = {
  version: number
  action: 'created' | 'edited' | 'deleted' | 'restored'
  changed_at: string
  changed_by: string | null
  type: TxnType
  occurred_on: string
  occurred_time: string | null
  posted_on?: string | null
  counted_on?: string | null
  category_id: string | null
  payee: string | null
  note: string | null
  entries: Entry[] | null
}

export type DeletedTxn = Pick<Transaction, 'id' | 'type' | 'occurred_on' | 'occurred_time' | 'category_id' | 'payee' | 'entries'> & {
  deleted_at: string
  deleted_by: string | null
}

export type TxnSummary = { count: number; spent: number; income: number; net: number; not_converted: number }

export type Dashboard = {
  currency: string | null
  rates_source: string | null
  net_worth: number
  net_worth_missing_rates: number
  assets: number
  debts: number
  spent_this_month: number
  spent_last_month: number
  income_this_month: number
  cashflow_6_months: { month: string; spent: number; income: number; not_converted: number }[]
  top_categories_this_month: { category_id: string | null; category: string; category_parent_id: string | null; spent: number; not_converted: number }[]
  budgets: { budget_id: string; category_id: string | null; category: string | null; excluded_category_ids: string[]; period: string; period_start: string; period_end: string; budget: number; spent: number; remaining: number; percent_used: number | null; not_converted: number }[]
  accounts: { account_id: string; name: string; kind: AccountKind; currency: string; balance: number; converted_balance: number | null; in_net_worth: boolean; pinned?: boolean }[]
  people: { contact_id: string; name: string; currency: string; owed_to_you: number; you_owe: number }[]
  recent_transactions: { id: string; type: TxnType; occurred_on: string; occurred_time: string; payee: string | null; category: string | null; amount: number | null; currency: string | null }[]
  upcoming: UpcomingItem[]
}

export type Contact = AiMarked & {
  id: string
  name: string
  note: string | null
  archived_at: string | null
  version: number
  currency: string | null // of their own account, which has the person's id
  balances: { currency: string; owed_to_you: number; you_owe: number }[]
}
// Only these account kinds can be tied to a person.
export const personKinds: readonly AccountKind[] = ['lent', 'loan']

export const budgetPeriods = ['daily', 'weekly', 'monthly', 'quarterly', 'yearly'] as const
export type BudgetPeriod = (typeof budgetPeriods)[number]
export type Budget = {
  id: string
  category_id: string | null
  excluded_category_ids: string[]
  period: BudgetPeriod
  amount: number
  starts_on: string
  ends_on: string | null
  version: number
  progress: { period_start: string; period_end: string; spent: number; remaining: number; percent_used: number; not_converted: number } | null
}

export const recurringUnits = ['day', 'week', 'month', 'year'] as const
export type RecurringUnit = (typeof recurringUnits)[number]
export type RecurringMode = 'auto' | 'remind'
export type RecurringPausedReason = 'archived' | 'creator_left' | 'failed'
export type Recurring = {
  id: string
  type: 'expense' | 'income' | 'transfer'
  account_id: string
  to_account_id: string | null
  amount: number
  category_id: string | null
  payee: string | null
  note: string | null
  count_next_month: boolean
  mode: RecurringMode
  every: number
  unit: RecurringUnit
  starts_on: string
  ends_on: string | null
  paused_at: string | null
  paused_reason: RecurringPausedReason | null
  version: number
  created_by: string | null
  created_at: string
  next_due_on: string | null
}

export type UpcomingItem = {
  kind: 'recurring' | 'card' | 'loan'
  recurring_id: string | null
  mode: RecurringMode | null
  type: Recurring['type'] | null
  account_id: string
  to_account_id: string | null
  account: string
  currency: string
  amount: number
  name: string
  due_on: string
  overdue: boolean
}

export type McpBook = { id: string; name: string; role: string; allowed: boolean; changes: boolean; shared: boolean }
export type McpConnection = { id: string; app: string; sends_to: string; created_at: string; last_used_at: string; books: string[]; write: string[] }
export type Mcp = { on: boolean; address: string; guide_url: string | null; books: McpBook[]; connections: McpConnection[]; waiting: number }
export type McpChange = {
  id: string; book_id: string; book: string; app: string; created_at: string; saved_at: string | null; can_save: boolean
  steps: AssistantStep[]; records: { type: 'transaction' | 'account' | 'contact' | 'category'; id: string }[]
}
export type McpConsent = { app: string; sends_to: string; books: McpBook[] }
