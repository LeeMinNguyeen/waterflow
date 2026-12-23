import { screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import type { Book } from '../lib/api'
import { currencies, fakeApi } from '../test/fakeApi'
import { desktop, renderApp } from '../test/render'
import { Assistant } from './Assistant'

vi.mock('../lib/uuid', () => ({ newId: () => 'c9' }))

const book = { id: 'b', name: 'Home', role: 'owner', base_currency: 'VND', timezone: 'UTC' } as Book
const base = '/v1/books/b/assistant'
const status = { on: true, key: 'server', questions_used: 3, monthly_limit: 100, auto_save: false }
const chat = { id: 'c1', title: 'March spending', shared: false, mine: true, created_at: '2026-12-01T00:00:00Z', last_message_at: '2026-12-01T00:00:00Z' }
const reply = (tools: unknown[] = []) => ({
  ...chat,
  messages: [
    { id: 'm1', role: 'user', content: 'Add my lunch', tools: [], error: null, created_at: '2026-12-01T00:00:00Z', drafts: [] },
    { id: 'm2', role: 'assistant', content: 'Here it is.', tools, error: null, created_at: '2026-12-01T00:00:01Z', drafts: [] },
  ],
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

describe('Assistant', () => {
  it('always says AI can make mistakes, in both languages', async () => {
    fakeApi(routes())
    const { unmount } = await renderApp(<Assistant book={book} />)
    expect(await screen.findByText("AI can make mistakes. Don't treat its answers as financial advice.")).toBeInTheDocument()
    unmount()
    await renderApp(<Assistant book={book} />, { lang: 'vi' })
    expect(await screen.findByText('AI có thể mắc lỗi. Đừng xem câu trả lời là lời khuyên tài chính.')).toBeInTheDocument()
  })

  it('asks a question in a new chat, shows the answer as it comes, then the kept one', async () => {
    const kept = { ...reply([{ name: 'spending', arguments: { from: '2026-03-01', to: '2026-03-31', by: 'category' } }]), id: 'c9' }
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
  })

  it('says why nothing can be asked', async () => {
    fakeApi(routes({ [`GET ${base}`]: { ...status, on: false } }))
    await renderApp(<Assistant book={book} />)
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
})
