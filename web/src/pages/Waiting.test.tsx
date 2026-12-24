import { screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it } from 'vitest'
import { fakeApi } from '../test/fakeApi'
import { renderApp } from '../test/render'
import { Waiting } from './Waiting'

const change = (id: string, over: object = {}) => ({
  id, book_id: 'a', book: 'Personal', app: 'Claude', created_at: new Date().toISOString(), saved_at: null, can_save: true,
  steps: [{ type: 'expense', date: '2026-12-24', amount: '185,000 VND', account: 'Cash', payee: 'Highlands' }],
  records: [{ type: 'transaction', id: 't' }], ...over,
})

describe('waiting changes', () => {
  it('saves one and keeps it on screen, saying it was marked', async () => {
    const api = fakeApi({ 'GET /v1/me/mcp/changes': [change('1')], 'POST /v1/me/mcp/changes/1/save': undefined })
    await renderApp(<Waiting bookId="a" />)
    const card = await screen.findByRole('region', { name: 'New expense' })
    expect(within(card).getByText('185,000 VND')).toBeInTheDocument()
    api.routes['GET /v1/me/mcp/changes'] = [change('1', { saved_at: '2026-12-24T00:00:00Z' })]
    await userEvent.click(within(card).getByRole('button', { name: 'Save' }))
    expect(await screen.findByText('Saved, and marked as added by AI for you.')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Open it' })).toBeInTheDocument()
  })

  it('leaves only Discard when the record changed meanwhile, or the book is view only', async () => {
    const api = fakeApi({ 'GET /v1/me/mcp/changes': [change('1'), change('2', { can_save: false })],
      'POST /v1/me/mcp/changes/1/save': new Response('{"detail":"conflict"}', { status: 409 }),
      'DELETE /v1/me/mcp/changes/1': undefined })
    await renderApp(<Waiting bookId="a" />)
    await userEvent.click(await screen.findByRole('button', { name: 'Save' }))
    expect(await screen.findByText(/Discard it and ask the app again/)).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Save' })).not.toBeInTheDocument()
    expect(screen.getByText('You can only view this book now, so you can’t save this.')).toBeInTheDocument()
    await userEvent.click(screen.getAllByRole('button', { name: 'Discard' })[0])
    await waitFor(() => expect(api.writes().at(-1)).toMatchObject({ method: 'DELETE' }))
  })

  it('shows an edit as before and after, and a loan with its new person once', async () => {
    fakeApi({ 'GET /v1/me/mcp/changes': [
      change('1', { steps: [{ was: { type: 'expense', amount: '46,000 VND' }, now: { type: 'expense', amount: '64,000 VND' } }] }),
      change('2', { steps: [{ name: 'Minh', currency: 'VND' }, { type: 'transfer', lending: 'i_lent', person: 'Minh', account: 'Bank', to_account: 'Minh', amount: '500,000 VND' }],
        records: [{ type: 'contact', id: 'p' }, { type: 'transaction', id: 'u' }] })] })
    await renderApp(<Waiting bookId="a" />)
    expect(await screen.findByText('46,000 VND → 64,000 VND')).toBeInTheDocument()
    const loan = screen.getByRole('region', { name: 'Money lent' })
    expect(within(loan).getByText('Minh (new person)')).toBeInTheDocument()
    expect(within(loan).getByText('From')).toBeInTheDocument()
  })

  it('dates a new account’s balance, and offers no Save once the record is gone', async () => {
    fakeApi({ 'GET /v1/me/mcp/changes': [change('1', { steps: [{ name: 'Spare', balance: '5,000 VND' }, { type: 'opening_balance', date: '2026-12-20' }],
      records: [{ type: 'account', id: 'n' }, { type: 'transaction', id: 'o' }] })],
      'POST /v1/me/mcp/changes/1/save': new Response('{"detail":"not_found"}', { status: 404 }) })
    await renderApp(<Waiting bookId="a" />)
    expect(await screen.findByText('20 Dec 2026')).toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: 'Save' }))
    await waitFor(() => expect(screen.queryByRole('button', { name: 'Save' })).not.toBeInTheDocument())
  })

  it('says when nothing waits', async () => {
    fakeApi({ 'GET /v1/me/mcp/changes': [change('9', { saved_at: '2026-12-24T00:00:00Z' })] })
    await renderApp(<Waiting bookId="a" />)
    expect(await screen.findByText(/Nothing is waiting/)).toBeInTheDocument()
  })
})
