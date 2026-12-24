import { screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { useNavigate } from 'react-router'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import type { Book } from '../lib/api'
import { currencies, fakeApi } from '../test/fakeApi'
import { desktop, renderApp } from '../test/render'
import { Assistant } from './Assistant'

vi.mock('../lib/uuid', () => ({ newId: () => 'c9' }))

const book = { id: 'b', name: 'Home', role: 'owner', base_currency: 'VND', timezone: 'UTC' } as Book
const base = '/v1/books/b/assistant'
const model = { provider_id: 'p', provider: 'Groq', model: 'm1', own_key: false }
const status = { on: true, key: 'server', questions_used: 3, monthly_limit: 100, auto_save: false, models: [model], default: model }
const chat = { id: 'c1', title: 'March spending', shared: false, mine: true, author: 'me', created_at: '2026-12-01T00:00:00Z', last_message_at: '2026-12-01T00:00:00Z' }
const reply = (drafts: unknown[] = [], tools: unknown[] = []) => ({
  ...chat,
  messages: [
    { id: 'm1', role: 'user', content: 'Add my lunch', tools: [], error: null, created_at: '2026-12-01T00:00:00Z', drafts: [] },
    { id: 'm2', role: 'assistant', content: 'Here it is.', tools, error: null, created_at: '2026-12-01T00:00:01Z', drafts },
  ],
})
const lunch = { type: 'expense', date: '2026-10-05', amount: '45,000 VND', account: 'Cash', payee: 'Kem' }
const draft = (over: object = {}) => ({
  id: 'd1', saved_at: null, auto: false, steps: [lunch], records: [{ type: 'transaction', id: 't1', gone: false }], ...over,
})
const sse = (...events: object[]) => new Response(events.map((e) => `data: ${JSON.stringify(e)}\n\n`).join(''))

const routes = (over: Record<string, unknown> = {}) => ({
  'GET /v1/currencies': currencies,
  [`GET ${base}`]: status,
  [`GET ${base}/chats`]: [chat],
  [`GET ${base}/chats/c1`]: reply(),
  ...over,
})

beforeEach(() => {
  localStorage.clear()
  desktop(true)
})

// Disabled until the status says a question can be asked.
async function box() {
  const found = await screen.findByRole('textbox', { name: 'Ask about this book' })
  await waitFor(() => expect(found).toBeEnabled())
  return found
}

function Back() {
  const navigate = useNavigate()
  return <button onClick={() => navigate(-1)}>history back</button>
}

describe('Assistant', () => {
  it('always says AI can make mistakes, in both languages', async () => {
    fakeApi(routes())
    const { unmount } = await renderApp(<Assistant book={book} />)
    expect(await screen.findByText("AI can make mistakes. Don't treat its answers as financial advice.")).toBeInTheDocument()
    unmount()
    await renderApp(<Assistant book={book} />, { lang: 'vi' })
    expect(await screen.findByText('AI có thể mắc lỗi. Đừng xem câu trả lời là lời khuyên tài chính.')).toBeInTheDocument()
  })

  it('asks with the model picked from the menu, grouped by whose key it is', async () => {
    const mine = { provider_id: 'q', provider: 'Gemini', model: 'g1', own_key: true }
    const api = fakeApi(routes({
      [`GET ${base}`]: { ...status, models: [model, mine] },
      [`POST ${base}/chats/c1/messages`]: () => sse({ type: 'done', message_id: 'm2' }),
    }))
    const user = userEvent.setup()
    await renderApp(<Assistant book={book} />, { route: '/?chat=c1' })
    await box()
    await user.click(await screen.findByRole('button', { name: 'Model: m1' }))
    expect(screen.getByText('Gemini · your key')).toBeInTheDocument()
    expect(screen.getByText('Doesn’t count toward your 100 questions')).toBeInTheDocument()
    await user.click(screen.getByRole('menuitemradio', { name: 'g1' }))
    await user.type(await box(), 'Hi')
    await user.click(screen.getByRole('button', { name: 'Send' }))
    await waitFor(() => expect(api.writes()[0].body).toEqual({ content: 'Hi', provider_id: 'q', model: 'g1', own_key: true }))
  })

  it('keeps a picked model to the chat it was picked in', async () => {
    const mine = { provider_id: 'q', provider: 'Gemini', model: 'g1', own_key: true }
    const api = fakeApi(routes({
      [`GET ${base}`]: { ...status, models: [model, mine] },
      [`POST ${base}/chats/c1/messages`]: () => sse({ type: 'done', message_id: 'm2' }),
    }))
    const user = userEvent.setup()
    await renderApp(<><Assistant book={book} /><Back /></>, { history: ['/?chat=c1', '/'] })
    await user.click(await screen.findByRole('button', { name: 'Model: m1' }))
    await user.click(screen.getByRole('menuitemradio', { name: 'g1' }))
    await user.click(screen.getByRole('button', { name: 'history back' }))
    await user.type(await box(), 'Hi')
    await user.click(screen.getByRole('button', { name: 'Send' }))
    await waitFor(() => expect(api.writes()[0].body).toEqual({ content: 'Hi' }))
  })

  it('says when the chat’s model isn’t allowed any more', async () => {
    fakeApi(routes({ [`GET ${base}/chats/c1`]: { ...reply(), provider_id: 'p', model: 'old', own_key: false } }))
    await renderApp(<Assistant book={book} />, { route: '/?chat=c1' })
    expect(await screen.findByText('old isn’t allowed here any more. This chat now uses m1.')).toBeInTheDocument()
  })

  it('asks a question in a new chat, shows the answer as it comes, then the kept one', async () => {
    const kept = { ...reply([], [{ name: 'spending', arguments: { from: '2026-03-01', to: '2026-03-31', by: 'category' } }]), id: 'c9' }
    const api = fakeApi(routes({
      [`GET ${base}/chats`]: [],
      [`GET ${base}/chats/c9`]: kept,
      [`POST ${base}/chats/c9/messages`]: () => sse({ type: 'text', text: 'Here it is.' }, { type: 'done', message_id: 'm2' }),
    }))
    const user = userEvent.setup()
    await renderApp(<Assistant book={book} />)
    await user.type(await box(), 'Why was March so high?')
    await user.click(screen.getByRole('button', { name: 'Send' }))
    expect(await screen.findByText('Spending by category, March 2026')).toBeInTheDocument()
    expect(screen.getByText('Here it is.')).toBeInTheDocument()
    expect(screen.getByTestId('where')).toHaveTextContent('chat=c9')
    expect(api.writes().map((c) => c.body)).toEqual([{ content: 'Why was March so high?' }])
    const listed = () => api.calls.filter((c) => c.method === 'GET' && c.path === `${base}/chats`).length
    const before = listed()
    // Read again for the name the server gives it.
    await waitFor(() => expect(listed()).toBeGreaterThan(before), { timeout: 4000 })
  })

  it('shows a draft and saves it only on Save', async () => {
    const api = fakeApi(routes({ [`GET ${base}/chats/c1`]: reply([draft()]), [`POST ${base}/chats/c1/drafts/d1/save`]: undefined }))
    const user = userEvent.setup()
    await renderApp(<Assistant book={book} />, { route: '/?chat=c1' })
    const card = await screen.findByRole('group', { name: 'Expense 45,000 VND' })
    expect(within(card).getByText('Kem')).toBeInTheDocument()
    expect(within(card).queryByRole('button', { name: 'Undo' })).toBeNull()
    expect(api.writes()).toEqual([])
    await user.click(within(card).getByRole('button', { name: 'Save' }))
    await waitFor(() => expect(api.writes().map((c) => c.path)).toEqual([`${base}/chats/c1/drafts/d1/save`]))
  })

  it('shows a new category on the card of its record', async () => {
    const two = draft({
      steps: [{ name: 'Pets', under: 'Personal', kind: 'expense' }, { ...lunch, category: 'Personal > Pets' }],
      records: [{ type: 'category', id: 'k1', gone: false }, { type: 'transaction', id: 't1', gone: false }],
    })
    fakeApi(routes({ [`GET ${base}/chats/c1`]: reply([two]) }))
    await renderApp(<Assistant book={book} />, { route: '/?chat=c1' })
    const card = await screen.findByRole('group', { name: 'Expense 45,000 VND' })
    expect(within(card).getByText('New category: Pets, under Personal')).toBeInTheDocument()
    expect(within(card).getByRole('button', { name: 'Save' })).toBeInTheDocument()
  })

  it("writes a draft's amounts and dates the reader's way", async () => {
    fakeApi(routes({ [`GET ${base}/chats/c1`]: reply([draft({ steps: [{ ...lunch, amount: '1,234,000.50 USD' }] })]) }))
    await renderApp(<Assistant book={book} />, { route: '/?chat=c1', lang: 'vi' })
    const card = await screen.findByRole('group', { name: 'Chi tiêu 1.234.000,50 USD' })
    expect(within(card).getByText('5 thg 10, 2026')).toBeInTheDocument()
  })

  it('shows what an edit changes', async () => {
    const edit = draft({ steps: [{ was: lunch, now: { ...lunch, payee: 'Banh' } }] })
    fakeApi(routes({ [`GET ${base}/chats/c1`]: reply([edit]) }))
    await renderApp(<Assistant book={book} />, { route: '/?chat=c1' })
    const card = await screen.findByRole('group', { name: 'Change: Expense 45,000 VND' })
    expect(within(card).getByText('Kem → Banh')).toBeInTheDocument()
  })

  it('undoes an automatically saved record by deleting what it made, newest first', async () => {
    const lent = draft({
      saved_at: '2026-12-01T00:00:00Z', auto: true,
      steps: [{ name: 'Lan', currency: 'VND' }, { ...lunch, type: 'transfer', lending: 'i_lent', person: 'Lan', to_account: 'Lan' }],
      records: [{ type: 'contact', id: 'p1', gone: false }, { type: 'transaction', id: 't1', gone: false }],
    })
    const api = fakeApi(routes({
      [`GET ${base}/chats/c1`]: reply([lent]),
      'DELETE /v1/books/b/transactions/t1': undefined,
      'GET /v1/books/b/transactions': { items: [], next: null },
      'DELETE /v1/books/b/contacts/p1': { deleted: true, archived: false },
    }))
    const user = userEvent.setup()
    await renderApp(<Assistant book={book} />, { route: '/?chat=c1' })
    await user.click(await screen.findByRole('button', { name: 'Undo' }))
    await waitFor(() => expect(api.writes().map((c) => c.url)).toEqual(
      ['/v1/books/b/transactions/t1?version=1', '/v1/books/b/contacts/p1?version=1']))
  })

  it('keeps a person who has other transactions when undoing, and says so', async () => {
    const lent = draft({
      saved_at: 'x', auto: true, steps: [{ name: 'Lan', currency: 'VND' }, { ...lunch, lending: 'i_lent', person: 'Lan' }],
      records: [{ type: 'contact', id: 'p1', gone: false }, { type: 'transaction', id: 't1', gone: false }],
    })
    const api = fakeApi(routes({
      [`GET ${base}/chats/c1`]: reply([lent]),
      'DELETE /v1/books/b/transactions/t1': undefined,
      'GET /v1/books/b/transactions': { items: [{ id: 't2' }], next: null },
    }))
    const user = userEvent.setup()
    await renderApp(<Assistant book={book} />, { route: '/?chat=c1' })
    await user.click(await screen.findByRole('button', { name: 'Undo' }))
    expect(await screen.findByText('Lan has other transactions, so they were kept.')).toBeInTheDocument()
    expect(api.writes().map((c) => c.path)).toEqual(['/v1/books/b/transactions/t1'])
  })

  it('leaves the box empty once the server took the question, even if the answer is lost', async () => {
    const api = fakeApi(routes({
      [`POST ${base}/chats/c1/messages`]: () => new Response(new ReadableStream({ start: (c) => c.error(new TypeError('lost')) })),
    }))
    const user = userEvent.setup()
    await renderApp(<Assistant book={book} />, { route: '/?chat=c1' })
    await user.type(await box(), 'Again{Enter}')
    expect(await screen.findByText(/reach the server/)).toBeInTheDocument()
    expect(screen.getByRole('textbox', { name: 'Ask about this book' })).toHaveValue('')
    expect(api.writes()).toHaveLength(1)
  })

  it('says when an automatically saved record was removed', async () => {
    const removed = draft({ saved_at: 'x', auto: true, records: [{ type: 'transaction', id: 't1', gone: true }] })
    fakeApi(routes({ [`GET ${base}/chats/c1`]: reply([removed]) }))
    await renderApp(<Assistant book={book} />, { route: '/?chat=c1' })
    expect(await screen.findByText('Saved, removed since')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Undo' })).toBeNull()
  })

  it('turns saving without asking on for this user', async () => {
    const api = fakeApi(routes({ [`PUT ${base}/auto-save`]: undefined }))
    const user = userEvent.setup()
    await renderApp(<Assistant book={book} />)
    await user.click(await screen.findByRole('switch', { name: 'Save new records without asking' }))
    await waitFor(() => expect(api.writes().map((c) => c.body)).toEqual([{ on: true }]))
  })

  it('lets a viewer ask but not save', async () => {
    fakeApi(routes({ [`GET ${base}/chats/c1`]: reply([draft()]) }))
    await renderApp(<Assistant book={{ ...book, role: 'viewer' }} />, { route: '/?chat=c1' })
    await screen.findByRole('group', { name: 'Expense 45,000 VND' })
    expect(screen.queryByRole('button', { name: 'Save' })).toBeNull()
    expect(screen.queryByRole('switch')).toBeNull()
  })

  it('shares a chat only once confirmed', async () => {
    const api = fakeApi(routes({ [`PUT ${base}/chats/c1/shared`]: undefined }))
    const user = userEvent.setup()
    await renderApp(<Assistant book={book} />, { route: '/?chat=c1' })
    await user.click(await screen.findByRole('button', { name: 'Chat actions' }))
    await user.click(screen.getByRole('menuitem', { name: 'Share with the book' }))
    expect(screen.getByText(/anyone who joins later/)).toBeInTheDocument()
    expect(api.writes()).toHaveLength(0)
    await user.click(screen.getByRole('button', { name: 'Share chat' }))
    await waitFor(() => expect(api.writes()[0].body).toEqual({ on: true }))
  })

  it("shows someone else's shared chat to read, with nothing to ask or change", async () => {
    const theirs = { ...chat, shared: true, mine: false, author: 'lan' }
    fakeApi(routes({ [`GET ${base}/chats`]: [theirs], [`GET ${base}/chats/c1`]: { ...reply([draft()]), ...theirs } }))
    await renderApp(<Assistant book={book} />, { route: '/?chat=c1' })
    expect(await screen.findByText('Shared by lan')).toBeInTheDocument()
    expect(screen.getByText('Only lan can ask in this chat.')).toBeInTheDocument()
    expect(screen.getByRole('list', { name: 'Shared by others' })).toBeInTheDocument()
    expect(screen.queryByRole('textbox', { name: 'Ask about this book' })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Chat actions' })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Save' })).not.toBeInTheDocument()
  })

  it('says why nothing can be asked', async () => {
    fakeApi(routes({ [`GET ${base}`]: { ...status, on: false } }))
    await renderApp(<Assistant book={book} />, { route: '/?chat=c1' })
    expect(await screen.findByText('The Assistant is off in this book.')).toBeInTheDocument()
    expect(screen.getByRole('textbox', { name: 'Ask about this book' })).toBeDisabled()
  })

  it('keeps the question in the box when the server refuses it', async () => {
    fakeApi(routes({ [`POST ${base}/chats/c1/messages`]: () => new Response(JSON.stringify({ detail: 'ai_limit' }), { status: 429 }) }))
    const user = userEvent.setup()
    await renderApp(<Assistant book={book} />, { route: '/?chat=c1' })
    await user.type(await box(), 'Again{Enter}')
    expect(await screen.findByText("No questions are left this month on the server's key.")).toBeInTheDocument()
    expect(screen.getByRole('textbox', { name: 'Ask about this book' })).toHaveValue('Again')
  })

  it("doesn't turn an answer's links or images into any", async () => {
    const evil = { ...reply(), messages: [{ ...reply().messages[1], content: '![x](https://example.invalid/?d=1) https://example.invalid' }] }
    fakeApi(routes({ [`GET ${base}/chats/c1`]: evil }))
    await renderApp(<Assistant book={book} />, { route: '/?chat=c1' })
    await screen.findByText(/example\.invalid/)
    expect(document.querySelector('img, a[href*="invalid"]')).toBeNull()
  })

  it('hides the amounts on a draft when amounts are hidden', async () => {
    localStorage.setItem('waterflow.hideAmounts', '1')
    fakeApi(routes({ [`GET ${base}/chats/c1`]: reply([draft()]) }))
    await renderApp(<Assistant book={book} />, { route: '/?chat=c1' })
    expect(await screen.findByRole('group', { name: 'Expense •••• VND' })).toBeInTheDocument()
  })

  it('sends the owner to turn it on, and anyone without a key to add one', async () => {
    fakeApi(routes({ [`GET ${base}`]: { ...status, on: false } }))
    const { unmount } = await renderApp(<Assistant book={book} />)
    expect(await screen.findByRole('link', { name: 'Turn it on in Settings' })).toHaveAttribute('href', '/books/b/settings/book/ai')
    expect(screen.queryByRole('textbox')).not.toBeInTheDocument()
    unmount()
    fakeApi(routes({ [`GET ${base}`]: { ...status, key: null } }))
    await renderApp(<Assistant book={book} />)
    expect(await screen.findByRole('link', { name: 'Add your key' })).toHaveAttribute('href', '/books/b/settings/you/ai-apps')
  })

  it('puts an example question in the box without sending it', async () => {
    const api = fakeApi(routes())
    await renderApp(<Assistant book={book} />)
    await box()
    await userEvent.click(screen.getByRole('button', { name: 'Add a coffee for 45k, cash' }))
    expect(screen.getByRole('textbox', { name: 'Ask about this book' })).toHaveValue('Add a coffee for 45k, cash')
    expect(api.writes()).toEqual([])
  })

  it('keeps the chats and saving without asking in the menu on a phone', async () => {
    desktop(false)
    const api = fakeApi(routes({ [`PUT ${base}/auto-save`]: undefined }))
    const user = userEvent.setup()
    await renderApp(<Assistant book={book} />)
    await box()
    await user.click(screen.getByRole('button', { name: 'Chat actions' }))
    expect(screen.getByRole('menuitem', { name: 'Chats' })).toBeInTheDocument()
    await user.click(screen.getByRole('menuitemcheckbox', { name: /Save new records without asking/ }))
    await waitFor(() => expect(api.writes().map((c) => c.body)).toEqual([{ on: true }]))
  })
})
