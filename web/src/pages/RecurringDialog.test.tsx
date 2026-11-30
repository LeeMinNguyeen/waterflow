import { screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it, vi } from 'vitest'
import type { Account, Book, Category, Recurring } from '../lib/api'
import { currencies, fakeApi } from '../test/fakeApi'
import { phone, renderApp } from '../test/render'
import { RecurringDialog } from './RecurringDialog'

const book: Book = { id: 'b1', name: 'Personal', base_currency: 'VND', timezone: 'Asia/Ho_Chi_Minh', role: 'owner', archived_at: null, version: 1 }
const account = (id: string, name: string, currency = 'VND'): Account => ({
  id, name, kind: 'cash', currency, balance: 0, last4: null, in_net_worth: true, contact_id: null, note: null, credit_limit: null,
  annual_fee: null, statement_day: null, payment_due_day: null, installment: null, installment_fee: null, interest_rate_bp: null,
  archived_at: null, version: 1,
})
const cat = (id: string, name: string, kind: Category['kind']): Category => ({ id, name, kind, parent_id: null, color: '#D97757', archived_at: null, version: 1 })
const accounts = [account('cash', 'Cash'), account('bank', 'Bank'), account('usd', 'Dollars', 'USD')]
const categories = [cat('food', 'Food', 'expense'), cat('salary', 'Salary', 'income'), cat('move', 'Moving', 'transfer')]

function server(extra: Record<string, unknown> = {}) {
  return fakeApi({
    'GET /v1/currencies': currencies,
    'GET /v1/books/b1/accounts': accounts,
    'GET /v1/books/b1/categories': categories,
    'GET /v1/books/b1/recurring': [],
    'POST /v1/books/b1/recurring': ({ body }: { body: unknown }) => body,
    ...extra,
  })
}
const pick = async (field: string | RegExp, option: string | RegExp) => {
  await userEvent.click(screen.getByRole('combobox', { name: field }))
  await userEvent.click(within(await screen.findByRole('listbox')).getByRole('option', { name: option }))
}
const save = () => userEvent.click(screen.getByRole('button', { name: 'Save' }))

describe('New recurring item (waterflow#106)', () => {
  it('sends an expense with its category, payee and schedule', async () => {
    const api = server()
    await renderApp(<RecurringDialog book={book} item={null} onClose={() => {}} />)
    await userEvent.type(await screen.findByLabelText(/^Amount/), '5000000')
    await pick('Account', 'Cash')
    await pick('Category', 'Food')
    await userEvent.type(screen.getByLabelText('Payee'), 'Rent')
    await save()
    await waitFor(() => expect(api.writes()).toHaveLength(1))
    expect(api.writes()[0].body).toMatchObject({
      id: expect.stringMatching(/^[0-9a-f-]{36}$/), type: 'expense', account_id: 'cash', amount: 5_000_000, category_id: 'food', payee: 'Rent',
      count_next_month: false, mode: 'auto', every: 1, unit: 'month', starts_on: expect.stringMatching(/^\d{4}-\d\d-\d\d$/),
    })
    expect(api.writes()[0].body).not.toHaveProperty('to_account_id')
  })

  it('sends an income, a reminder, every 2 weeks, counted in the next month', async () => {
    const api = server()
    await renderApp(<RecurringDialog book={book} item={null} onClose={() => {}} />)
    await userEvent.click(await screen.findByRole('button', { name: 'Income' }))
    await userEvent.type(screen.getByLabelText(/^Amount/), '20000000')
    await pick('Account', 'Bank')
    await pick('Category', 'Salary')
    await userEvent.click(screen.getByRole('checkbox', { name: 'Count in next month' }))
    await pick('When it is due', 'Remind me')
    await userEvent.clear(screen.getByLabelText('Every'))
    await userEvent.type(screen.getByLabelText('Every'), '2')
    await pick('Period', 'weeks')
    await save()
    await waitFor(() => expect(api.writes()).toHaveLength(1))
    expect(api.writes()[0].body).toMatchObject({ type: 'income', account_id: 'bank', category_id: 'salary', count_next_month: true, mode: 'remind', every: 2, unit: 'week' })
  })

  it('sends a transfer between accounts in one currency, with no category and no count in next month', async () => {
    const api = server()
    await renderApp(<RecurringDialog book={book} item={null} onClose={() => {}} />)
    await userEvent.click(await screen.findByRole('button', { name: 'Transfer' }))
    expect(screen.queryByRole('checkbox', { name: 'Count in next month' })).not.toBeInTheDocument()
    expect(screen.queryByRole('combobox', { name: 'Category' })).not.toBeInTheDocument()
    await userEvent.type(screen.getByLabelText(/^Amount/), '100000')
    await pick('From account', 'Cash')
    await userEvent.click(screen.getByRole('combobox', { name: 'To account' }))
    const options = within(await screen.findByRole('listbox')).getAllByRole('option').map((o) => o.textContent)
    expect(options).toEqual(['Bank'])
    await userEvent.click(within(screen.getByRole('listbox')).getByRole('option', { name: 'Bank' }))
    await save()
    await waitFor(() => expect(api.writes()).toHaveLength(1))
    expect(api.writes()[0].body).toMatchObject({ type: 'transfer', account_id: 'cash', to_account_id: 'bank', amount: 100_000, count_next_month: false })
    expect(api.writes()[0].body).not.toHaveProperty('category_id', 'food')
  })

  it('says each occurrence counts in the month after its own date', async () => {
    server()
    await renderApp(<RecurringDialog book={book} item={null} onClose={() => {}} />)
    await userEvent.click(await screen.findByRole('checkbox', { name: 'Count in next month' }))
    expect(screen.getByText('Each one counts in the month after its date')).toBeInTheDocument()
    expect(screen.queryByText(/^Counts in /)).not.toBeInTheDocument()
  })

  it('shows a refusal from the server', async () => {
    server({ 'POST /v1/books/b1/recurring': () => new Response(JSON.stringify({ detail: 'recurring_limit' }), { status: 409 }) })
    await renderApp(<RecurringDialog book={book} item={null} onClose={() => {}} />)
    await userEvent.type(await screen.findByLabelText(/^Amount/), '1000')
    await pick('Account', 'Cash')
    await save()
    expect(await screen.findByText('This book has reached the limit of recurring items.')).toBeInTheDocument()
  })
})

describe('Edit a recurring item (waterflow#106)', () => {
  const item: Recurring = {
    id: 'r1', type: 'expense', account_id: 'cash', to_account_id: null, amount: 5_000_000, category_id: 'food', payee: 'Rent', note: null,
    count_next_month: false, mode: 'auto', every: 1, unit: 'month', starts_on: '2026-10-01', ends_on: '2026-12-31', paused_at: null,
    paused_reason: null, version: 4, created_by: 'u1', created_at: '2026-10-01T00:00:00Z', next_due_on: '2026-12-01',
  }

  it('sends only what changed, with the version', async () => {
    const api = server({ 'PATCH /v1/books/b1/recurring/r1': item })
    const onClose = vi.fn()
    await renderApp(<RecurringDialog book={book} item={item} onClose={onClose} />)
    const amount = await screen.findByLabelText(/^Amount/)
    await waitFor(() => expect(amount).toHaveValue('5,000,000'))
    expect(screen.getByText('Changes apply from today on.')).toBeInTheDocument()
    await userEvent.clear(amount)
    await userEvent.type(amount, '6000000')
    await save()
    await waitFor(() => expect(api.writes()).toHaveLength(1))
    expect(api.writes()[0]).toMatchObject({ method: 'PATCH', path: '/v1/books/b1/recurring/r1', body: { version: 4, amount: 6_000_000 } })
    expect(Object.keys(api.writes()[0].body as object).sort()).toEqual(['amount', 'version'])
    await waitFor(() => expect(onClose).toHaveBeenCalled())
  })

  it('sends null when ends on is cleared, and for a cleared payee', async () => {
    const api = server({ 'PATCH /v1/books/b1/recurring/r1': item })
    await renderApp(<RecurringDialog book={book} item={item} onClose={() => {}} />)
    const ends = await screen.findByRole('group', { name: /^Ends/ })
    await userEvent.click(within(ends.closest('.MuiFormControl-root') as HTMLElement).getByRole('button', { name: /clear/i }))
    await userEvent.clear(screen.getByLabelText('Payee'))
    await save()
    await waitFor(() => expect(api.writes()).toHaveLength(1))
    expect(api.writes()[0].body).toEqual({ version: 4, ends_on: null, payee: null })
  })
})

describe('on a phone (waterflow#106)', () => {
  afterEach(() => phone(false))

  it('renders full screen and saves from the button at the bottom', async () => {
    phone(true)
    const api = server()
    await renderApp(<RecurringDialog book={book} item={null} onClose={() => {}} />)
    expect(await screen.findByRole('button', { name: 'Expense' })).toHaveAttribute('aria-pressed', 'true')
    await userEvent.type(screen.getByLabelText(/^Amount/), '45000')
    await userEvent.click(screen.getByRole('button', { name: 'Food' }))
    await pick('Account', 'Cash')
    await save()
    await waitFor(() => expect(api.writes()).toHaveLength(1))
    expect(api.writes()[0].body).toMatchObject({ type: 'expense', account_id: 'cash', amount: 45_000, category_id: 'food' })
  })
})
