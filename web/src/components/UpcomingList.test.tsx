import { screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it } from 'vitest'
import type { Account, Book, UpcomingItem } from '../lib/api'
import { shiftDay, todayIn } from '../lib/labels'
import { PayDialog } from '../pages/PayDialog'
import { currencies, fakeApi } from '../test/fakeApi'
import { phone, renderApp } from '../test/render'
import { UpcomingList } from './UpcomingList'

const book: Book = { id: 'b1', name: 'Personal', base_currency: 'VND', timezone: 'Asia/Ho_Chi_Minh', role: 'owner', archived_at: null, version: 1 }
const blank = { last4: null, in_net_worth: true, contact_id: null, note: null, credit_limit: null, annual_fee: null, statement_day: null,
  installment: null, installment_fee: null, payment_due_day: null, interest_rate_bp: null, archived_at: null, version: 1 }
const account = (id: string, name: string, over: Partial<Account> = {}): Account =>
  ({ ...blank, id, name, kind: 'cash', currency: 'VND', balance: 0, ...over })
const cash = account('cash', 'Cash')
const bank = account('bank', 'Bank')
const usd = account('usd', 'Dollars', { currency: 'USD' })
const closed = account('old', 'Old wallet', { archived_at: '2026-01-01T00:00:00Z' })
const visa = account('visa', 'Visa', { kind: 'credit_card', last4: '3317' })

const today = todayIn(book.timezone)
const row = (over: Partial<UpcomingItem>): UpcomingItem => ({
  kind: 'recurring', recurring_id: 'r1', mode: 'remind', type: 'expense', account_id: 'cash', to_account_id: null, account: 'Cash',
  currency: 'VND', amount: 500_000, name: 'EVN', due_on: today, overdue: false, ...over,
})
const rent = row({ recurring_id: 'rent', name: 'Rent', mode: 'auto', due_on: shiftDay(today, 1), amount: 5_000_000 })
const late = row({ recurring_id: 'late', name: 'Internet', due_on: shiftDay(today, -3), overdue: true })
const salary = row({ recurring_id: 'sal', name: 'Salary', type: 'income', due_on: shiftDay(today, 9), amount: 20_000_000 })
const move = row({ recurring_id: 'mv', name: 'Savings', type: 'transfer', mode: 'auto', to_account_id: 'bank', account: 'Cash', amount: 100_000,
  due_on: shiftDay(today, 3) })
const bill = row({ kind: 'card', recurring_id: null, mode: null, type: null, account_id: 'visa', account: 'Visa', name: 'Visa', amount: 3_000_000,
  due_on: shiftDay(today, 5) })
const loan = row({ kind: 'loan', recurring_id: null, mode: null, type: null, account_id: 'visa', account: 'Visa', name: 'Car loan', amount: 2_000_000,
  due_on: shiftDay(today, 6) })

function server(extra: Record<string, unknown> = {}) {
  return fakeApi({
    'GET /v1/currencies': currencies,
    'GET /v1/books/b1/accounts': [cash, bank, usd, closed, visa],
    'GET /v1/books/b1/contacts': [],
    'GET /v1/books/b1/budgets': [],
    'POST /v1/books/b1/recurring/late/pay': {},
    'POST /v1/books/b1/recurring/rent/pay': {},
    'POST /v1/books/b1/recurring/mv/pay': {},
    'POST /v1/books/b1/recurring/late/skip': undefined,
    ['DELETE /v1/books/b1/recurring/late/skip/' + late.due_on]: undefined,
    ...extra,
  })
}
const list = (items: UpcomingItem[], props: Partial<Parameters<typeof UpcomingList>[0]> = {}, role: Book['role'] = 'owner') =>
  renderApp(<UpcomingList book={{ ...book, role }} items={items} empty="Nothing" {...props} />)
const rowOf = (name: string) => screen.getByText(name).closest('li') as HTMLElement
const body = (api: ReturnType<typeof fakeApi>, suffix: string) => api.writes().find((c) => c.path.endsWith(suffix))?.body as Record<string, unknown>

afterEach(() => phone(false))

describe('the Upcoming list (waterflow#106)', () => {
  it('keeps the API order and says Today, Tomorrow, a short date and overdue', async () => {
    server()
    await list([late, row({}), rent, salary])
    await screen.findByText('Internet')
    expect(screen.getAllByRole('listitem').map((li) => li.textContent)).toEqual(
      ['Internet', 'EVN', 'Rent', 'Salary'].map((name) => expect.stringMatching(`^${name}`)))
    expect(rowOf('Internet')).toHaveTextContent(/Overdue · \d+ \w+/)
    expect(rowOf('EVN')).toHaveTextContent('Today')
    expect(rowOf('Rent')).toHaveTextContent('Tomorrow')
    expect(rowOf('Salary')).toHaveTextContent(/\d+ \w+/)
    expect(within(rowOf('Internet')).getByText(/Overdue/)).toHaveStyle({ color: '#C9372C' })
    expect(within(rowOf('EVN')).getByText('Today')).not.toHaveStyle({ color: '#C9372C' })
  })

  it('shows the account and the mode under the name, and a bill as a bill', async () => {
    server()
    await list([row({}), rent, bill, loan])
    await screen.findByText('EVN')
    expect(rowOf('EVN')).toHaveTextContent('Cash · Reminder')
    expect(rowOf('Rent')).toHaveTextContent('Cash · Automatic')
    expect(rowOf('Car loan')).toHaveTextContent('Loan installment')
    expect(rowOf('Car loan')).not.toHaveTextContent('Visa')
    expect(screen.getByText('Card bill')).toBeInTheDocument()
    expect(rowOf('Visa')).toHaveTextContent(/^VisaCard bill/)
  })

  it('signs each amount by type: out for an expense and a bill, in for income, plain for a transfer', async () => {
    server()
    await list([row({}), salary, move, bill])
    await screen.findByText('−₫500,000')
    expect(screen.getByText('+₫20,000,000')).toBeInTheDocument()
    expect(screen.getByText('₫100,000')).toBeInTheDocument()
    expect(screen.getByText('−₫3,000,000')).toBeInTheDocument()
  })

  it('shows at most limit rows, and the empty text with none', async () => {
    server()
    const { unmount } = await list([late, row({}), rent, salary], { limit: 2 })
    await screen.findByText('Internet')
    expect(screen.getAllByRole('listitem')).toHaveLength(2)
    unmount()
    await list([])
    expect(await screen.findByText('Nothing')).toBeInTheDocument()
  })

  it('opens Pay prefilled from a reminder, and sends the amount, the day and the date', async () => {
    const api = server()
    await list([late])
    await userEvent.click(await screen.findByRole('button', { name: 'Pay' }))
    const dialog = await screen.findByRole('dialog', { name: /^Pay Internet · / })
    expect(within(dialog).getByRole('textbox', { name: /Amount/ })).toHaveValue('500,000')
    expect(within(dialog).getByRole('combobox', { name: /Account/ })).toHaveTextContent('Cash')
    await userEvent.click(within(dialog).getByRole('button', { name: 'Save' }))
    await waitFor(() => expect(body(api, '/late/pay')).toBeDefined())
    expect(body(api, '/late/pay')).toEqual({ id: expect.any(String), due_on: late.due_on, amount: 500_000, occurred_on: today })
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
    expect(await screen.findByText('Transaction saved')).toBeInTheDocument()
  })

  it('sends account_id only when another account was picked', async () => {
    const api = server()
    await list([late])
    await userEvent.click(await screen.findByRole('button', { name: 'Pay' }))
    const dialog = await screen.findByRole('dialog')
    await userEvent.click(within(dialog).getByRole('combobox', { name: /Account/ }))
    await userEvent.click(await screen.findByRole('option', { name: 'Bank' }))
    await userEvent.click(within(dialog).getByRole('button', { name: 'Save' }))
    await waitFor(() => expect(body(api, '/late/pay')).toBeDefined())
    expect(body(api, '/late/pay')).toMatchObject({ account_id: 'bank' })
  })

  it('offers only open accounts in the same currency', async () => {
    server()
    await list([late])
    await userEvent.click(await screen.findByRole('button', { name: 'Pay' }))
    await userEvent.click(await screen.findByRole('combobox', { name: /Account/ }))
    const names = (await screen.findAllByRole('option')).map((o) => o.textContent)
    expect(names).toEqual(expect.arrayContaining(['Cash', 'Bank']))
    expect(names).not.toContain('Dollars')
    expect(names).not.toContain('Old wallet')
  })

  it('never lets a transfer change its accounts', async () => {
    const api = server()
    await list([move])
    await userEvent.click(await screen.findByRole('button', { name: 'Actions for Savings' }))
    await userEvent.click(await screen.findByRole('menuitem', { name: 'Record now' }))
    const dialog = await screen.findByRole('dialog')
    expect(within(dialog).queryByRole('combobox', { name: /Account/ })).not.toBeInTheDocument()
    await userEvent.click(within(dialog).getByRole('button', { name: 'Save' }))
    await waitFor(() => expect(body(api, '/mv/pay')).toBeDefined())
    expect(body(api, '/mv/pay')).not.toHaveProperty('account_id')
  })

  it('gives an automatic row only the menu, with Record now and Skip this one', async () => {
    const api = server()
    await list([rent])
    await screen.findByText('Rent')
    expect(screen.queryByRole('button', { name: 'Pay' })).not.toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: 'Actions for Rent' }))
    expect(screen.getAllByRole('menuitem').map((m) => m.textContent)).toEqual(['Record now', 'Skip this one'])
    await userEvent.click(screen.getByRole('menuitem', { name: 'Record now' }))
    await userEvent.click(await screen.findByRole('button', { name: 'Save' }))
    await waitFor(() => expect(body(api, '/rent/pay')).toMatchObject({ due_on: rent.due_on, amount: 5_000_000 }))
  })

  it('skips a day and Undo brings it back', async () => {
    const api = server()
    await list([late])
    await userEvent.click(await screen.findByRole('button', { name: 'Actions for Internet' }))
    expect(screen.getAllByRole('menuitem').map((m) => m.textContent)).toEqual(['Skip this one'])
    await userEvent.click(screen.getByRole('menuitem', { name: 'Skip this one' }))
    await waitFor(() => expect(body(api, '/late/skip')).toEqual({ due_on: late.due_on }))
    await userEvent.click(await screen.findByRole('button', { name: 'Undo' }))
    await waitFor(() => expect(api.writes().map((c) => `${c.method} ${c.path}`)).toContain(`DELETE /v1/books/b1/recurring/late/skip/${late.due_on}`))
  })

  it('opens the account of a card or loan row, for a viewer too', async () => {
    server()
    const { unmount } = await list([bill])
    await userEvent.click(await screen.findByText(/Card bill/))
    expect(await screen.findByText('Account details')).toBeInTheDocument()
    unmount()
    await list([loan], {}, 'viewer')
    await userEvent.click(await screen.findByText('Car loan'))
    expect(await screen.findByText('Account details')).toBeInTheDocument()
  })

  it('gives a viewer the rows and no actions', async () => {
    server()
    await list([late, rent], {}, 'viewer')
    await screen.findByText('Internet')
    expect(screen.queryByRole('button')).not.toBeInTheDocument()
  })
})

describe('the Pay dialog (waterflow#106)', () => {
  it('shows the API error in the dialog', async () => {
    server({ 'POST /v1/books/b1/recurring/late/pay': () => new Response(JSON.stringify({ detail: 'recurring_paid' }), { status: 409 }) })
    await list([late])
    await userEvent.click(await screen.findByRole('button', { name: 'Pay' }))
    await userEvent.click(await screen.findByRole('button', { name: 'Save' }))
    expect(await screen.findByText('This day is already recorded.')).toBeInTheDocument()
    expect(screen.getByRole('dialog')).toBeInTheDocument()
  })

  it('keeps the same id when a failed Pay is retried', async () => {
    let calls = 0
    const api = server({
      'POST /v1/books/b1/recurring/late/pay': () => (++calls === 1 ? new Response(JSON.stringify({ detail: 'unexpected_error' }), { status: 500 }) : {}),
    })
    await list([late])
    await userEvent.click(await screen.findByRole('button', { name: 'Pay' }))
    await userEvent.click(await screen.findByRole('button', { name: 'Save' }))
    await screen.findByRole('alert')
    await userEvent.click(screen.getByRole('button', { name: 'Save' }))
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
    const posts = api.writes().filter((c) => c.path.endsWith('/late/pay'))
    expect(posts).toHaveLength(2)
    expect((posts[0].body as { id: string }).id).toBe((posts[1].body as { id: string }).id)
  })

  it('saves from the phone layout with the big Save', async () => {
    phone(true)
    const api = server()
    await renderApp(<PayDialog book={book} item={late} onClose={() => {}} />)
    await userEvent.click(await screen.findByRole('button', { name: 'Save' }))
    await waitFor(() => expect(body(api, '/late/pay')).toMatchObject({ amount: 500_000, due_on: late.due_on }))
  })
})
