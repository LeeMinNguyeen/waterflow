import { screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it } from 'vitest'
import { fakeApi } from '../test/fakeApi'
import { renderApp } from '../test/render'
import { BookAiApps, ServerAiApps } from './McpSwitches'

const books = [{ id: 'a', name: 'Personal', role: 'owner', allowed: true, shared: false }]
const mcp = (over: object = {}) => ({ on: true, address: 'https://money.example.com/v1/mcp', books, connections: [], ...over })

describe('the AI apps switches', () => {
  it('has a switch for the server, and one for a book that asks first', async () => {
    const api = fakeApi({ 'GET /v1/me/mcp': mcp({ books: [{ ...books[0], allowed: false }] }),
      'PUT /v1/admin/mcp': undefined, 'PUT /v1/books/a/mcp': undefined })
    await renderApp(<><ServerAiApps /><BookAiApps bookId="a" /></>)
    await userEvent.click(await screen.findByRole('switch', { name: /Let people connect/ }))
    await waitFor(() => expect(api.writes()[0].body).toEqual({ on: false }))
    const own = screen.getByRole('switch', { name: /Members may connect/ })
    expect(own).toBeDisabled()
    await userEvent.click(screen.getByRole('checkbox'))
    await userEvent.click(own)
    await waitFor(() => expect(api.writes()[1].body).toEqual({ on: true, confirm: true }))
  })
})
