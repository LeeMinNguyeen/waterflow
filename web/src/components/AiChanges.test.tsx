import { act, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it, vi } from 'vitest'
import type { Book } from '../lib/api'
import { fakeApi } from '../test/fakeApi'
import { renderApp } from '../test/render'
import { AiChanges, UNDO_MS } from './AiChanges'

const book = { id: 'a', name: 'Personal', role: 'owner', timezone: 'Asia/Ho_Chi_Minh', base_currency: 'VND' } as Book
const change = (id: string, payee: string, over: object = {}) => ({
  id, book_id: 'a', book: 'Personal', app: 'Claude', created_at: new Date().toISOString(), saved_at: null, can_save: true,
  steps: [{ type: 'expense', date: '2026-12-01', amount: '85,000 VND', account: 'Cash', category: 'Food', payee }],
  records: [{ type: 'transaction', id: `t${id}` }], ...over,
})
const edit = change('3', 'Grab', { steps: [{ was: { type: 'expense', amount: '46,000 VND', payee: 'Grab' }, now: { type: 'expense', amount: '64,000 VND', payee: 'Grab' } }] })
const away = change('4', 'Elsewhere', { book_id: 'b', book: 'Household' })
const server = (changes: unknown[], more: Record<string, unknown> = {}) =>
  fakeApi({ 'GET /v1/me/mcp': { on: true, waiting: changes.length }, 'GET /v1/me/mcp/changes': changes, ...more })

afterEach(() => vi.useRealTimers())

describe('AI changes on the Overview', () => {
  it('lists this book’s, saves the new ones one by one and reports a failure', async () => {
    const api = server([change('1', 'Pho'), change('2', 'Coop'), edit, away], {
      'POST /v1/me/mcp/changes/1/save': undefined,
      'POST /v1/me/mcp/changes/2/save': new Response('{"detail":"conflict"}', { status: 409 }),
    })
    await renderApp(<AiChanges book={book} accounts={[]} />)
    expect(await screen.findByText('3 AI changes to check')).toBeInTheDocument()
    expect(screen.getByRole('link', { name: '1 more in Household' })).toHaveAttribute('href', '/waiting')
    const grab = screen.getByRole('group', { name: 'Grab' })
    expect(within(grab).getByText('46,000 VND → 64,000 VND')).toBeInTheDocument()
    expect(within(grab).getByRole('link', { name: 'Review' })).toHaveAttribute('href', '/waiting/3')
    expect(within(grab).queryByRole('button', { name: 'Save' })).not.toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: 'Save 2 new' }))
    expect(await screen.findByText('Saved to your book')).toBeInTheDocument()
    expect(await screen.findByText(/1 couldn’t be saved/)).toBeInTheDocument()
    expect(api.writes().map((c) => c.path)).toEqual(['/v1/me/mcp/changes/1/save', '/v1/me/mcp/changes/2/save'])
    const coop = screen.getByRole('group', { name: 'Coop' })
    expect(within(coop).queryByRole('button', { name: 'Save' })).not.toBeInTheDocument()
    expect(within(coop).getByRole('button', { name: 'Discard' })).toBeInTheDocument()
  })

  it('shows the note a change would save', async () => {
    server([change('1', 'Pho', { steps: [{ type: 'expense', date: '2026-12-01', amount: '85,000 VND', account: 'Cash', category: 'Food', payee: 'Pho', note: 'two bowls' }] })])
    await renderApp(<AiChanges book={book} accounts={[]} />)
    expect(within(await screen.findByRole('group', { name: 'Pho' })).getByText('Note: two bowls')).toBeInTheDocument()
  })

  it('sends a discard only after the time to undo it', async () => {
    const api = server([change('1', 'Pho')], { 'DELETE /v1/me/mcp/changes/1': undefined })
    vi.useFakeTimers({ shouldAdvanceTime: true })
    const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime })
    await renderApp(<AiChanges book={book} accounts={[]} />)
    await user.click(await screen.findByRole('button', { name: 'Discard' }))
    await user.click(screen.getByRole('button', { name: 'Undo' }))
    await act(() => vi.advanceTimersByTimeAsync(UNDO_MS + 100))
    expect(api.writes()).toHaveLength(0)
    await user.click(screen.getByRole('button', { name: 'Discard' }))
    await act(() => vi.advanceTimersByTimeAsync(UNDO_MS + 100))
    await waitFor(() => expect(api.writes().map((c) => c.method)).toEqual(['DELETE']))
  })

  it('sends a pending discard on leaving, once', async () => {
    const api = server([change('1', 'Pho')], { 'DELETE /v1/me/mcp/changes/1': undefined })
    const page = await renderApp(<AiChanges book={book} accounts={[]} />)
    await userEvent.click(await screen.findByRole('button', { name: 'Discard' }))
    page.unmount()
    await waitFor(() => expect(api.writes().map((c) => c.method)).toEqual(['DELETE']))
  })

  it('sends a pending discard when the page is closed or reloaded, in a request that outlives it', async () => {
    const api = server([change('1', 'Pho')], { 'DELETE /v1/me/mcp/changes/1': undefined })
    const fetched = vi.spyOn(window, 'fetch')
    await renderApp(<AiChanges book={book} accounts={[]} />)
    await userEvent.click(await screen.findByRole('button', { name: 'Discard' }))
    act(() => { window.dispatchEvent(new Event('pagehide')) })
    await waitFor(() => expect(api.writes().map((c) => c.method)).toEqual(['DELETE']))
    expect(fetched.mock.calls.find(([, init]) => init?.method === 'DELETE')?.[1]?.keepalive).toBe(true)
    expect(screen.queryByRole('button', { name: 'Undo' })).not.toBeInTheDocument()
  })

  it('offers no undo once the discard is sent, and leaves a failed discard out of save all', async () => {
    let fail = () => {}
    const api = server([change('1', 'Pho'), change('2', 'Coop'), change('5', 'Tea')], {
      'DELETE /v1/me/mcp/changes/1': () => new Promise((resolve) => { fail = () => resolve(new Response('{}', { status: 500 })) }),
    })
    vi.useFakeTimers({ shouldAdvanceTime: true })
    const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime })
    await renderApp(<AiChanges book={book} accounts={[]} />)
    await user.click(within(await screen.findByRole('group', { name: 'Pho' })).getByRole('button', { name: 'Discard' }))
    await act(() => vi.advanceTimersByTimeAsync(UNDO_MS + 100))
    expect(screen.queryByRole('button', { name: 'Undo' })).not.toBeInTheDocument()
    expect(screen.queryByRole('group', { name: 'Pho' })).not.toBeInTheDocument()
    await act(async () => fail())
    expect(await screen.findByRole('group', { name: 'Pho' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Save 2 new' })).toBeInTheDocument()
    expect(api.writes()).toHaveLength(1)
  })

  it('shows what a change between currencies records on both sides', async () => {
    server([change('1', 'Move', { steps: [{ type: 'transfer', amount: '10.00 USD', amount_received: '250,000 VND', account: 'Dollars', to_account: 'Cash' }] })])
    await renderApp(<AiChanges book={book} accounts={[]} />)
    expect(await screen.findByText(/10.00 USD → 250,000 VND/)).toBeInTheDocument()
  })

  it('shows nothing when only other books have changes', async () => {
    server([away])
    await renderApp(<AiChanges book={book} accounts={[]} />)
    await waitFor(() => expect(screen.queryByRole('region')).not.toBeInTheDocument())
  })
})
