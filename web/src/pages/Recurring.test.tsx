import { screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it } from 'vitest'
import type { Account, Book, Category, Recurring as Item, UpcomingItem } from '../lib/api'
import { currencies, fakeApi } from '../test/fakeApi'
import { renderApp } from '../test/render'
import { Recurring } from './Recurring'

const book: Book = { id: 'b1', name: 'Personal', base_currency: 'VND', timezone: 'Asia/Ho_Chi_Minh', role: 'owner', archived_at: null, version: 1 }
const account = (id: string, name: string): Account => ({
  id, name, kind: 'cash', currency: 'VND', balance: 0, last4: null, in_net_worth: true, contact_id: null, note: null, credit_limit: null,
  annual_fee: null, statement_day: null, payment_due_day: null, installment: null, installment_fee: null, interest_rate_bp: null,
  archived_at: null, version: 1,
})
const cash = account('cash', 'Cash')
const bank = account('bank', 'Bank')
const salary: Category = { id: 'salary', name: 'Salary', kind: 'income', parent_id: null, color: null, archived_at: null, version: 1 }

const item = (over: Partial<Item>): Item => ({
  id: 'r0', type: 'expense', account_id: 'cash', to_account_id: null, amount: 1_000_000, category_id: null, payee: null, note: null,
  count_next_month: false, mode: 'auto', every: 1, unit: 'month', starts_on: '2026-01-01', ends_on: null, paused_at: null, paused_reason: null,
  version: 3, created_by: 'u1', created_at: '2026-01-01T00:00:00Z', next_due_on: '2026-12-01', ...over,
})
const rent = item({ id: 'rent', payee: 'Rent', amount: 5_000_000, next_due_on: '2026-12-05' })
const pay = item({ id: 'pay', type: 'income', category_id: 'salary', amount: 20_000_000, every: 2, unit: 'week', mode: 'remind', next_due_on: '2026-12-02' })
const move = item({ id: 'move', type: 'transfer', to_account_id: 'bank', account_id: 'cash', amount: 100_000, unit: 'day', ends_on: '2026-12-31', next_due_on: '2026-12-03' })
const byHand = item({ id: 'hand', payee: 'Gym', paused_at: '2026-11-01T00:00:00Z', paused_reason: null, next_due_on: '2026-12-01' })
const archived = item({ id: 'arch', payee: 'Old', paused_at: '2026-11-01T00:00:00Z', paused_reason: 'archived' })
const left = item({ id: 'left', payee: 'Left', paused_at: '2026-11-01T00:00:00Z', paused_reason: 'creator_left' })
const failed = item({ id: 'fail', payee: 'Broken', paused_at: '2026-11-01T00:00:00Z', paused_reason: 'failed' })
const ended = item({ id: 'end', payee: 'Done', next_due_on: null, ends_on: '2026-06-30' })

function server(items: Item[], extra: Record<string, unknown> = {}, role: Book['role'] = 'owner') {
  return {
    api: fakeApi({
      'GET /v1/currencies': currencies,
      'GET /v1/books/b1/accounts': [cash, bank],
      'GET /v1/books/b1/categories': [salary],
      'GET /v1/books/b1/recurring': items,
      ...extra,
    }),
    book: { ...book, role },
  }
}
const rowOf = (name: string) => screen.getByText(name).closest('li') as HTMLElement

describe('the Recurring list (waterflow#106)', () => {
  it('shows the name, amount, schedule, next day and mode of each item', async () => {
    const s = server([rent, pay, move])
    await renderApp(<Recurring book={s.book} />)
    await screen.findByText('−₫5,000,000')
    expect(rowOf('Rent')).toHaveTextContent('Rent−₫5,000,000Every month · Next 5 Dec 2026 · Automatic')
    expect(rowOf('Salary')).toHaveTextContent('Salary+₫20,000,000Every 2 weeks · Next 2 Dec 2026 · Reminder')
    expect(rowOf('Cash')).toHaveTextContent('Cash₫100,000Every day until 31 Dec 2026 · Next 3 Dec 2026 · Automatic')
  })

  it('sorts by next day, with paused and ended items last', async () => {
    const s = server([byHand, ended, rent, pay, move])
    await renderApp(<Recurring book={s.book} />)
    await screen.findByText('Rent')
    expect(screen.getAllByRole('listitem').map((li) => li.textContent)).toEqual(
      ['Salary', 'Cash', 'Rent', 'Gym', 'Done'].map((name) => expect.stringMatching(`^${name}`)))
  })

  it('says Paused, and why', async () => {
    const s = server([byHand, archived, left, failed])
    await renderApp(<Recurring book={s.book} />)
    await screen.findByText('Gym')
    expect(rowOf('Gym')).toHaveTextContent('Paused')
    expect(rowOf('Gym')).not.toHaveTextContent('Paused:')
    expect(rowOf('Old')).toHaveTextContent('Paused: its book or an account was archived')
    expect(rowOf('Left')).toHaveTextContent("Paused: its creator can't add to this book any more")
    expect(rowOf('Broken')).toHaveTextContent('Paused: adding it failed')
  })

  it('says Ended when there is no next day', async () => {
    const s = server([item({ id: 'end', payee: 'Done', next_due_on: null, ends_on: '2026-06-30' })])
    await renderApp(<Recurring book={s.book} />)
    expect(await screen.findByText(/Ended/)).toBeInTheDocument()
  })

  it('says Starts, not Ended, for an item whose first day is still far off, and sorts it with the live ones', async () => {
    const far = item({ id: 'far', payee: 'Insurance', unit: 'year', starts_on: '2999-03-01', next_due_on: null })
    const s = server([byHand, far, rent])
    await renderApp(<Recurring book={s.book} />)
    await screen.findByText('Insurance')
    expect(rowOf('Insurance')).toHaveTextContent('Every year · Starts 1 Mar 2999 · Automatic')
    expect(rowOf('Insurance')).not.toHaveTextContent('Ended')
    expect(screen.getAllByRole('listitem').map((li) => li.textContent)).toEqual(
      ['Rent', 'Insurance', 'Gym'].map((name) => expect.stringMatching(`^${name}`)))
  })

  it('explains itself when empty', async () => {
    const s = server([])
    await renderApp(<Recurring book={s.book} />)
    expect(await screen.findByText(/Things that come back on a schedule/)).toBeInTheDocument()
  })

  it('gives a viewer no New and no menus', async () => {
    const s = server([rent], {}, 'viewer')
    await renderApp(<Recurring book={s.book} />)
    await screen.findByText('Rent')
    expect(screen.queryByRole('button', { name: 'New' })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /Actions for/ })).not.toBeInTheDocument()
  })

  it('opens the New dialog', async () => {
    const s = server([])
    await renderApp(<Recurring book={s.book} />)
    await userEvent.click(await screen.findByRole('button', { name: 'New' }))
    expect(await screen.findByRole('dialog', { name: 'New recurring item' })).toBeInTheDocument()
  })
})

describe('the Upcoming section (waterflow#106)', () => {
  const due = (over: Partial<UpcomingItem>): UpcomingItem => ({
    kind: 'recurring', recurring_id: 'rent', mode: 'remind', type: 'expense', account_id: 'cash', to_account_id: null, account: 'Cash',
    currency: 'VND', amount: 5_000_000, name: 'Rent', due_on: '2999-01-01', overdue: false, ...over,
  })

  it('lists the next 30 days above the items, every row', async () => {
    const rows = Array.from({ length: 8 }, (_, i) => due({ recurring_id: `r${i}`, name: `Bill ${i}` }))
    const s = server([], { 'GET /v1/books/b1/upcoming?days=30': rows })
    await renderApp(<Recurring book={s.book} />)
    const section = await screen.findByRole('region', { name: 'Upcoming' })
    expect(within(section).getAllByRole('listitem')).toHaveLength(8)
    expect(section.compareDocumentPosition(screen.getByText(/Things that come back/)) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
  })

  it('says so when nothing is due', async () => {
    const s = server([rent], { 'GET /v1/books/b1/upcoming?days=30': [] })
    await renderApp(<Recurring book={s.book} />)
    expect(await screen.findByText('Nothing due in the next 30 days.')).toBeInTheDocument()
  })

  it('is left out of a book with no items and nothing due', async () => {
    const s = server([], { 'GET /v1/books/b1/upcoming?days=30': [] })
    await renderApp(<Recurring book={s.book} />)
    await screen.findByText(/Things that come back/)
    expect(screen.queryByRole('region', { name: 'Upcoming' })).not.toBeInTheDocument()
    expect(screen.queryByText('Nothing due in the next 30 days.')).not.toBeInTheDocument()
  })
})

describe('Pause, Resume and Delete (waterflow#106)', () => {
  const menu = async (name: string, action: string) => {
    await userEvent.click(await screen.findByRole('button', { name: `Actions for ${name}` }))
    await userEvent.click(await screen.findByRole('menuitem', { name: action }))
  }

  it('pauses with the version it was shown with', async () => {
    const s = server([rent], { 'PATCH /v1/books/b1/recurring/rent': { ...rent, paused_at: 'x' } })
    await renderApp(<Recurring book={s.book} />)
    await menu('Rent', 'Pause')
    await waitFor(() => expect(s.api.writes()).toHaveLength(1))
    expect(s.api.writes()[0]).toMatchObject({ method: 'PATCH', path: '/v1/books/b1/recurring/rent', body: { version: 3, paused: true } })
  })

  it('resumes a paused item', async () => {
    const s = server([byHand], { 'PATCH /v1/books/b1/recurring/hand': byHand })
    await renderApp(<Recurring book={s.book} />)
    await menu('Gym', 'Resume')
    await waitFor(() => expect(s.api.writes()).toHaveLength(1))
    expect(s.api.writes()[0].body).toEqual({ version: 3, paused: false })
  })

  it('shows why a resume was refused', async () => {
    const refuse = () => new Response(JSON.stringify({ detail: 'creator_left' }), { status: 409 })
    const s = server([left], { 'PATCH /v1/books/b1/recurring/left': refuse })
    await renderApp(<Recurring book={s.book} />)
    await menu('Left', 'Resume')
    expect(await screen.findByText(/can no longer add transactions to this book/)).toBeInTheDocument()
  })

  it('asks before deleting, then sends the version', async () => {
    const s = server([rent], { 'DELETE /v1/books/b1/recurring/rent?version=3': undefined })
    await renderApp(<Recurring book={s.book} />)
    await menu('Rent', 'Delete')
    const confirm = await screen.findByRole('dialog')
    expect(confirm).toHaveTextContent('The transactions it already added stay.')
    expect(s.api.writes()).toHaveLength(0)
    await userEvent.click(within(confirm).getByRole('button', { name: 'Delete' }))
    await waitFor(() => expect(s.api.writes()).toHaveLength(1))
    expect(s.api.writes()[0]).toMatchObject({ method: 'DELETE', url: '/v1/books/b1/recurring/rent?version=3' })
  })

  it('does not delete when cancelled', async () => {
    const s = server([rent])
    await renderApp(<Recurring book={s.book} />)
    await menu('Rent', 'Delete')
    await userEvent.click(within(await screen.findByRole('dialog')).getByRole('button', { name: 'Cancel' }))
    expect(s.api.writes()).toHaveLength(0)
  })
})
