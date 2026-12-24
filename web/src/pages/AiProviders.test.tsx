import { screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it } from 'vitest'
import { fakeApi } from '../test/fakeApi'
import { renderApp } from '../test/render'
import { AiProviders } from './AiProviders'

const openai = { id: 'p', name: 'OpenAI', base_url: 'https://api.openai.com/v1', model: 'm' }
const ai = (over: object = {}) => ({ providers: [openai], server: null, own_key: null, monthly_limit: 100, ...over })
const server = { provider_id: 'p', has_key: true, usable: true, monthly_limit: 100 }
const routes = (over: Record<string, unknown> = {}) => ({
  'GET /v1/me/mcp': { on: false, address: '', guide_url: null, books: [], connections: [] }, 'GET /v1/ai': ai(), ...over })
const click = (name: string) => userEvent.click(screen.getByRole('button', { name }))

describe('AI providers', () => {
  it('adds the first provider', async () => {
    const api = fakeApi(routes({ 'GET /v1/ai': ai({ providers: [] }), 'POST /v1/admin/ai/providers': openai }))
    await renderApp(<AiProviders />)
    expect(await screen.findByText('Add a provider first.')).toBeInTheDocument()
    await click('Add provider')
    await userEvent.type(screen.getByRole('textbox', { name: /Name/ }), 'OpenAI')
    await userEvent.type(screen.getByRole('textbox', { name: /Address/ }), 'https://api.openai.com/v1')
    await userEvent.type(screen.getByRole('textbox', { name: /Model/ }), 'm')
    await click('Add provider')
    await waitFor(() => expect(api.writes()[0].body).toEqual({ name: 'OpenAI', base_url: 'https://api.openai.com/v1', model: 'm' }))
  })

  it('says what a test found', async () => {
    fakeApi(routes({ 'GET /v1/ai': ai({ server }), 'POST /v1/admin/ai/providers/p/test': { ok: false, problem: 'ai_key_refused' } }))
    await renderApp(<AiProviders />)
    await userEvent.click(await screen.findByRole('button', { name: 'Test' }))
    expect(await screen.findByText('The AI provider refused the key.')).toBeInTheDocument()
  })

  it('says no key was sent, and drops the result once the key is removed', async () => {
    let now: object | null = null
    fakeApi(routes({ 'GET /v1/ai': () => ai({ server: now }), 'POST /v1/admin/ai/providers/p/test': { ok: false, problem: 'ai_key_refused' },
      'DELETE /v1/admin/ai/server': () => { now = null } }))
    const { unmount } = await renderApp(<AiProviders />)
    await userEvent.click(await screen.findByRole('button', { name: 'Test' }))
    expect(await screen.findByText(/none was sent/)).toBeInTheDocument()
    unmount()
    now = server
    await renderApp(<AiProviders />)
    await userEvent.click(await screen.findByRole('button', { name: 'Test' }))
    expect(await screen.findByText('The AI provider refused the key.')).toBeInTheDocument()
    await click('Remove')
    await waitFor(() => expect(screen.queryByText('The AI provider refused the key.')).not.toBeInTheDocument())
  })

  it('warns what deleting takes with it before doing it', async () => {
    const api = fakeApi(routes({ 'DELETE /v1/admin/ai/providers/p': undefined }))
    await renderApp(<AiProviders />)
    await userEvent.click(await screen.findByRole('button', { name: 'Edit' }))
    await click('Delete provider')
    expect(screen.getByText(/every key saved for it/)).toBeInTheDocument()
    expect(api.writes()).toHaveLength(0)
    await click('Delete provider')
    await waitFor(() => expect(api.writes()[0].method).toBe('DELETE'))
  })

  it('saves the server’s key, or none, only once ticked', async () => {
    const api = fakeApi(routes({ 'PUT /v1/admin/ai/server': undefined }))
    await renderApp(<AiProviders />)
    await userEvent.click(await screen.findByRole('button', { name: 'Set the server’s key' }))
    expect(screen.getByRole('button', { name: 'Save key' })).toBeDisabled()
    await userEvent.click(screen.getByRole('checkbox'))
    await click('Save key')
    await waitFor(() => expect(api.writes()[0].body).toEqual({ provider_id: 'p', confirmed: true }))
  })

  it('needs a key to replace a saved one, not to move to a model without one', async () => {
    const local = { id: 'l', name: 'Local', base_url: 'http://10.0.0.2/v1', model: 'q' }
    fakeApi(routes({ 'GET /v1/ai': ai({ providers: [local, openai], server }) }))
    await renderApp(<AiProviders />)
    await userEvent.click(await screen.findByRole('button', { name: 'Replace' }))
    await userEvent.click(screen.getByRole('checkbox'))
    expect(screen.getByRole('button', { name: 'Save key' })).toBeDisabled()
    await userEvent.click(screen.getByRole('combobox', { name: 'Provider' }))
    await userEvent.click(screen.getByRole('option', { name: 'Local' }))
    await userEvent.click(screen.getByRole('checkbox'))
    expect(screen.getByRole('button', { name: 'Save key' })).toBeEnabled()
  })

  it('changes the monthly limit, within what the server takes', async () => {
    const api = fakeApi(routes({ 'GET /v1/ai': ai({ server }), 'PATCH /v1/admin/ai/server': undefined }))
    await renderApp(<AiProviders />)
    const box = await screen.findByRole('textbox', { name: 'Questions per person each month' })
    await userEvent.clear(box)
    expect(screen.getByRole('button', { name: 'Save' })).toBeDisabled()
    await userEvent.type(box, '20')
    await click('Save')
    await waitFor(() => expect(api.writes()[0].body).toEqual({ monthly_limit: 20 }))
  })

  it('asks for an unreadable key again', async () => {
    fakeApi(routes({ 'GET /v1/ai': ai({ server: { ...server, usable: false } }) }))
    await renderApp(<AiProviders />)
    await userEvent.click(await screen.findByRole('button', { name: 'Enter the key again' }))
    expect(screen.getByLabelText('Key')).toBeInTheDocument()
  })
})
