import { screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { fakeApi } from '../test/fakeApi'
import { renderApp } from '../test/render'
import { Connect } from './Connect'

const book = (id: string, name: string, over: object = {}) => ({ id, name, role: 'owner', allowed: true, changes: false, shared: false, ...over })
const route = '/connect?client_id=c1&redirect_uri=https%3A%2F%2Fclaude.ai%2Fcb&response_type=code&code_challenge=x&code_challenge_method=S256&state=s&extra=1'

afterEach(() => vi.unstubAllGlobals())

describe('an AI app asking to read', () => {
  function server() {
    const assign = vi.fn()
    vi.stubGlobal('location', { ...window.location, assign })
    const api = fakeApi({
      'GET /v1/me': { id: 'u', profile: { username: 'linh' } },
      'GET /v1/oauth/authorize': { app: 'Claude', sends_to: 'claude.ai',
        books: [book('a', 'Personal'), book('b', 'Household', { shared: true }), book('c', 'Trip fund', { allowed: false })] },
      'POST /v1/oauth/authorize': { redirect: 'https://claude.ai/cb?code=1' },
    })
    return { api, assign }
  }

  it('sends only the ticked books, and goes where the server says', async () => {
    const { api, assign } = server()
    await renderApp(<Connect />, { route })
    const allow = await screen.findByRole('button', { name: 'Allow Claude to read' })
    expect(allow).toBeDisabled()
    expect(screen.getByRole('checkbox', { name: /Trip fund/ })).toBeDisabled()
    expect(screen.getByText('Shared: it reads the others’ entries too')).toBeInTheDocument()
    await userEvent.click(screen.getByRole('checkbox', { name: /Household/ }))
    await userEvent.click(allow)
    await waitFor(() => expect(assign).toHaveBeenCalledWith('https://claude.ai/cb?code=1'))
    expect(api.writes()[0].body).toEqual({ client_id: 'c1', redirect_uri: 'https://claude.ai/cb', response_type: 'code',
      code_challenge: 'x', code_challenge_method: 'S256', state: 's', approve: true, books: ['b'], write: [] })
  })

  it('asks to prepare changes only when chosen', async () => {
    const { api } = server()
    api.routes['GET /v1/oauth/authorize'] = { app: 'Claude', sends_to: 'claude.ai', books: [book('a', 'Personal', { changes: true })] }
    await renderApp(<Connect />, { route })
    expect(await screen.findByRole('radio', { name: /Read only/ })).toBeChecked()
    await userEvent.click(screen.getByRole('checkbox', { name: /Personal/ }))
    await userEvent.click(screen.getByRole('radio', { name: /Read and prepare changes/ }))
    await userEvent.click(screen.getByRole('button', { name: 'Allow Claude to read and prepare' }))
    await waitFor(() => expect(api.writes()[0].body).toMatchObject({ books: ['a'], write: ['a'] }))
  })

  it('points an owner to the switch of a book that is off', async () => {
    const { api } = server()
    api.routes['GET /v1/oauth/authorize'] = { app: 'Claude', sends_to: 'claude.ai', books: [book('a', 'Personal', { allowed: false })] }
    await renderApp(<Connect />, { route })
    expect(await screen.findByRole('link', { name: "Turn them on in the book's settings" })).toHaveAttribute('href', '/books/a/settings/book/ai')
    expect(screen.getByRole('checkbox', { name: /Personal/ })).toBeDisabled()
  })

  it('cancels with no book', async () => {
    const { api, assign } = server()
    await renderApp(<Connect />, { route })
    await userEvent.click(await screen.findByRole('button', { name: 'Cancel' }))
    await waitFor(() => expect(assign).toHaveBeenCalled())
    expect(api.writes()[0].body).toMatchObject({ approve: false, books: [] })
  })
})
