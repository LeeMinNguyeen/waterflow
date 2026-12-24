import { screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it } from 'vitest'
import { fakeApi } from '../test/fakeApi'
import { renderApp } from '../test/render'
import { AiProviders } from './AiProviders'

const openai = { id: 'p', name: 'OpenAI', base_url: 'https://api.openai.com/v1', model: 'm', models: ['m'], server_key: null as object | null }
const keyed = { ...openai, server_key: { has_key: true, usable: true } }
const ai = (providers: object[] = [openai], over: object = {}) => ({
  providers, server: null, own_key: null, own_keys: [], own_keys_allowed: true, default: null, choice: null, monthly_limit: 100, ...over })
const listed = { models: ['m', 'n'], problem: null }
const routes = (over: Record<string, unknown> = {}) => ({
  'GET /v1/me/mcp': { on: false, address: '', guide_url: null, books: [], connections: [] }, 'GET /v1/ai': ai(),
  'POST /v1/admin/ai/models': listed, ...over })
const click = (name: string | RegExp) => userEvent.click(screen.getByRole('button', { name }))
const type = (name: string | RegExp, text: string) => userEvent.type(screen.getByRole('textbox', { name }), text)

describe('AI providers', () => {
  it('adds a provider in two steps and saves nothing before the second', async () => {
    const api = fakeApi(routes({ 'GET /v1/ai': ai([]), 'POST /v1/admin/ai/providers': openai, 'PUT /v1/admin/ai/providers/p/key': undefined }))
    await renderApp(<AiProviders />)
    await userEvent.click(await screen.findByRole('button', { name: 'Add provider' }))
    await click('Groq')
    await userEvent.type(screen.getByLabelText('Server’s key (optional)'), 'sk-1')
    expect(screen.getByRole('button', { name: 'Get models' })).toBeDisabled()
    await userEvent.click(screen.getByRole('checkbox'))
    await click('Get models')
    await userEvent.click(await screen.findByRole('checkbox', { name: 'n' }))
    expect(api.writes().map((w) => w.path)).toEqual(['/v1/admin/ai/models'])
    await click('Allow 1 model')
    await waitFor(() => expect(api.writes().slice(1).map((w) => [w.path, w.body])).toEqual([
      ['/v1/admin/ai/providers', { name: 'Groq', base_url: 'https://api.groq.com/openai/v1', models: ['n'] }],
      ['/v1/admin/ai/providers/p/key', { key: 'sk-1', confirmed: true }]]))
  })

  it('adds a provider with no key and no model ticked, so all are allowed', async () => {
    const api = fakeApi(routes({ 'GET /v1/ai': ai([]), 'POST /v1/admin/ai/providers': openai }))
    await renderApp(<AiProviders />)
    await userEvent.click(await screen.findByRole('button', { name: 'Add provider' }))
    await click('Groq')
    await click('Get models')
    await userEvent.click(await screen.findByRole('button', { name: 'Allow all models' }))
    await waitFor(() => expect(api.writes().slice(1).map((w) => w.body)).toEqual(
      [{ name: 'Groq', base_url: 'https://api.groq.com/openai/v1', models: [] }]))
  })

  it('drops the typed key when the address changes', async () => {
    fakeApi(routes({ 'GET /v1/ai': ai([]) }))
    await renderApp(<AiProviders />)
    await userEvent.click(await screen.findByRole('button', { name: 'Add provider' }))
    await click('OpenAI')
    await userEvent.type(screen.getByLabelText('Server’s key (optional)'), 'sk-openai')
    await userEvent.click(screen.getByRole('checkbox'))
    await click('Groq')
    expect(screen.getByLabelText('Server’s key (optional)')).toHaveValue('')
    expect(screen.getByRole('checkbox')).not.toBeChecked()
  })

  it('takes typed names when there is no list, and saves no key without the tick', async () => {
    const api = fakeApi(routes({ 'GET /v1/ai': ai([]), 'POST /v1/admin/ai/models': { models: [], problem: 'ai_no_list' },
      'POST /v1/admin/ai/providers': openai }))
    await renderApp(<AiProviders />)
    await userEvent.click(await screen.findByRole('button', { name: 'Add provider' }))
    await type(/Name/, 'Home')
    await type(/Address/, 'http://10.0.0.2/v1')
    await click('Get models')
    expect(await screen.findByText(/didn’t send a list/)).toBeInTheDocument()
    await type('Model name', 'llama')
    await click('Add')
    await click('Allow 1 model')
    await waitFor(() => expect(api.writes()).toHaveLength(2))
  })

  it('allows the ticked models and says which one can’t read a book', async () => {
    const api = fakeApi(routes({ 'GET /v1/ai': ai([keyed], { default: { provider_id: 'p', model: 'm' } }),
      'POST /v1/admin/ai/models/test': { ok: false, problem: 'ai_no_tools' }, 'PUT /v1/admin/ai/providers/p/models': keyed }))
    await renderApp(<AiProviders />)
    await userEvent.click(await screen.findByRole('button', { name: 'Manage' }))
    await userEvent.click(await screen.findByRole('button', { name: 'Test n' }))
    expect(await screen.findByText('Answers, but can’t read your book')).toBeInTheDocument()
    await userEvent.click(screen.getByRole('checkbox', { name: 'n' }))
    await click('Save 2 models')
    await waitFor(() => expect(api.writes().at(-1)?.body).toEqual({ models: ['m', 'n'] }))
  })

  it('says the server has no key when a test fails without one', async () => {
    fakeApi(routes({ 'POST /v1/admin/ai/models/test': { ok: false, problem: 'ai_model_failed' } }))
    await renderApp(<AiProviders />)
    await userEvent.click(await screen.findByRole('button', { name: 'Manage' }))
    await userEvent.click(await screen.findByRole('button', { name: 'Test n' }))
    expect(await screen.findByText(/which may be why/)).toBeInTheDocument()
  })

  it('saves and removes a provider’s server key', async () => {
    let now: typeof openai = openai
    const api = fakeApi(routes({ 'GET /v1/ai': () => ai([now]), 'PUT /v1/admin/ai/providers/p/key': () => { now = keyed },
      'DELETE /v1/admin/ai/providers/p/key': () => { now = openai } }))
    await renderApp(<AiProviders />)
    await userEvent.click(await screen.findByRole('button', { name: 'Manage' }))
    await click('Set the server’s key')
    expect(screen.getByRole('button', { name: 'Save key' })).toBeDisabled()
    await userEvent.click(screen.getByRole('checkbox', { name: /I understand/ }))
    await click('Save key')
    await userEvent.click(await screen.findByRole('button', { name: 'Remove' }))
    await waitFor(() => expect(api.writes().filter((w) => w.path.endsWith('/key')).map((w) => w.method)).toEqual(['PUT', 'DELETE']))
  })

  it('warns what deleting takes with it before doing it', async () => {
    const api = fakeApi(routes({ 'DELETE /v1/admin/ai/providers/p': undefined }))
    await renderApp(<AiProviders />)
    await userEvent.click(await screen.findByRole('button', { name: 'Manage' }))
    await click('Delete provider')
    expect(screen.getByText(/every key saved for it/)).toBeInTheDocument()
    await click('Delete provider')
    await waitFor(() => expect(api.writes().at(-1)?.method).toBe('DELETE'))
  })

  it('sets the default model, own keys and the monthly limit', async () => {
    const api = fakeApi(routes({ 'PUT /v1/admin/ai/default': undefined, 'PATCH /v1/admin/ai/server': undefined }))
    await renderApp(<AiProviders />)
    await userEvent.click(await screen.findByRole('combobox', { name: 'Model' }))
    await userEvent.click(screen.getByRole('option', { name: 'm · OpenAI' }))
    await userEvent.click(screen.getByRole('switch', { name: 'Let people add their own key' }))
    const box = screen.getByRole('textbox', { name: 'Questions per person each month' })
    await userEvent.clear(box)
    await userEvent.type(box, '20')
    await click('Save')
    await waitFor(() => expect(api.writes().map((w) => w.body)).toEqual([
      { provider_id: 'p', model: 'm' }, { own_keys: false }, { monthly_limit: 20 }]))
  })
})
