import { screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it } from 'vitest'
import { isPublicAddress } from '../lib/mcp'
import { fakeApi } from '../test/fakeApi'
import { renderApp } from '../test/render'
import { AiApps } from './AiApps'

const books = [{ id: 'a', name: 'Personal', role: 'owner', allowed: true, changes: true, shared: false },
  { id: 'b', name: 'Household', role: 'owner', allowed: true, changes: false, shared: true }]
const connection = { id: 'k', app: 'Claude', sends_to: 'claude.ai', created_at: '2026-01-01T00:00:00Z', last_used_at: '2026-01-02T00:00:00Z', books: ['a', 'b'], write: [] }
const mcp = (over: object = {}) => ({ on: true, address: 'https://money.example.com/v1/mcp', guide_url: 'https://site.example/docs/ai-apps/', books, connections: [], waiting: 0, ...over })

describe('AI apps', () => {
  it('tells how to connect', async () => {
    fakeApi({ 'GET /v1/me/mcp': mcp() })
    await renderApp(<AiApps />)
    expect(await screen.findByRole('textbox', { name: 'Your Waterflow address' })).toHaveValue('https://money.example.com/v1/mcp')
  })

  it('says when an AI service could not reach the address', async () => {
    fakeApi({ 'GET /v1/me/mcp': mcp({ address: 'http://192.168.1.5:8080/v1/mcp' }) })
    await renderApp(<AiApps />)
    expect(await screen.findByRole('link', { name: 'Open the setup guide' })).toHaveAttribute('href', 'https://site.example/docs/ai-apps/')
    expect(screen.queryByRole('textbox')).not.toBeInTheDocument()
  })

  it('changes an app’s books and disconnects it', async () => {
    const api = fakeApi({ 'GET /v1/me/mcp': mcp({ connections: [connection] }),
      'PUT /v1/me/mcp/connections/k': undefined, 'DELETE /v1/me/mcp/connections/k': undefined })
    await renderApp(<AiApps />)
    expect(await screen.findByText('Reads Personal and Household')).toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: 'Change access' }))
    await userEvent.click(screen.getByRole('checkbox', { name: /Household/ }))
    await userEvent.click(screen.getByRole('button', { name: 'Save' }))
    await waitFor(() => expect(api.writes()[0]).toMatchObject({ method: 'PUT', body: { books: ['a'], write: [] } }))
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
    await userEvent.click(screen.getByRole('button', { name: 'Disconnect' }))
    await waitFor(() => expect(api.writes()[1].method).toBe('DELETE'))
  })

  it('lets an app prepare changes only where the book allows it, and says where', async () => {
    const api = fakeApi({ 'GET /v1/me/mcp': mcp({ connections: [connection] }), 'PUT /v1/me/mcp/connections/k': undefined })
    await renderApp(<AiApps />)
    await userEvent.click(await screen.findByRole('button', { name: 'Change access' }))
    expect(screen.queryByRole('checkbox', { name: /May prepare changes/ })).not.toBeInTheDocument()
    await userEvent.click(screen.getByRole('radio', { name: /Read and prepare changes/ }))
    expect(screen.getByRole('checkbox', { name: 'May prepare changes: Personal' })).toBeChecked()
    expect(screen.getByRole('checkbox', { name: 'May prepare changes: Household' })).toBeDisabled()
    await userEvent.click(screen.getByRole('button', { name: 'Save' }))
    await waitFor(() => expect(api.writes()[0].body).toEqual({ books: ['a', 'b'], write: ['a'] }))
  })

  it('warns that going back to read only drops what waits', async () => {
    const api = fakeApi({ 'GET /v1/me/mcp': mcp({ connections: [{ ...connection, write: ['a'] }] }), 'PUT /v1/me/mcp/connections/k': undefined })
    await renderApp(<AiApps />)
    expect(await screen.findByText('Reads Personal and Household. Prepares changes in Personal')).toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: 'Change access' }))
    expect(screen.getByText(/deletes the changes still waiting from Claude/)).toBeInTheDocument()
    await userEvent.click(screen.getByRole('radio', { name: /Read only/ }))
    await userEvent.click(screen.getByRole('button', { name: 'Save' }))
    await waitFor(() => expect(api.writes()[0].body).toEqual({ books: ['a', 'b'], write: [] }))
  })

  it('says how many changes wait and links to them', async () => {
    fakeApi({ 'GET /v1/me/mcp': mcp({ connections: [connection], waiting: 3 }) })
    await renderApp(<AiApps />)
    expect(await screen.findByRole('link', { name: /3 changes are waiting for you/ })).toHaveAttribute('href', '/waiting')
  })

  it('drops a book that was turned off from what it saves', async () => {
    const off = [books[0], { ...books[1], allowed: false }]
    const api = fakeApi({ 'GET /v1/me/mcp': mcp({ books: off, connections: [connection] }), 'PUT /v1/me/mcp/connections/k': undefined,
      'DELETE /v1/me/mcp/connections/k': new Response('{"detail":"not_found"}', { status: 404 }) })
    await renderApp(<AiApps />)
    await userEvent.click(await screen.findByRole('button', { name: 'Change access' }))
    await userEvent.click(screen.getByRole('button', { name: 'Save' }))
    await waitFor(() => expect(api.writes()[0].body).toEqual({ books: ['a'], write: [] }))
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
    await userEvent.click(screen.getByRole('button', { name: 'Disconnect' }))
    await waitFor(() => expect(api.writes()).toHaveLength(2))
    expect(screen.queryByText('Not found.')).not.toBeInTheDocument()
  })

  it('counts a public name that starts like a home number as public', () => {
    expect(isPublicAddress('https://10.example.com')).toBe(true)
  })

  it.each(['http://money.example.com', 'https://localhost', 'https://nas.local', 'https://10.0.0.2', 'https://172.20.1.1', 'https://100.80.0.1', 'https://[::1]'])(
    'counts %s as a home address', (address) => expect(isPublicAddress(address)).toBe(false))
})
