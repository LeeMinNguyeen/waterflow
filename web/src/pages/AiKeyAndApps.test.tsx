import { screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it } from 'vitest'
import { fakeApi } from '../test/fakeApi'
import { renderApp } from '../test/render'
import { AiKeyAndApps } from './AiKeyAndApps'

const openai = { id: 'p', name: 'OpenAI', base_url: 'https://api.openai.com/v1', model: 'm', models: ['m'], server_key: null }
const groq = { ...openai, id: 'g', name: 'Groq', server_key: { has_key: true, usable: true } }
const saved = { provider_id: 'p', usable: true, saved_at: '2026-12-24T10:00:00Z' }
const ai = (over: object = {}) => ({
  providers: [openai], server: null, own_key: null, own_keys: [], own_keys_allowed: true, default: null, choice: null, monthly_limit: 100, ...over })
const off = { 'GET /v1/me/mcp': { on: false, address: '', guide_url: null, books: [], connections: [] } }

describe('AI key and apps', () => {
  it('saves a key once the warning is ticked, then tests it', async () => {
    const api = fakeApi({ ...off, 'GET /v1/ai': ai(), 'PUT /v1/ai/key': undefined, 'POST /v1/ai/key/test': { ok: false, problem: 'ai_key_refused' } })
    await renderApp(<AiKeyAndApps />)
    await userEvent.click(await screen.findByRole('button', { name: 'Add a key for OpenAI' }))
    await userEvent.type(screen.getByLabelText('Key'), 'sk-test')
    const save = screen.getByRole('button', { name: 'Save and test' })
    expect(save).toBeDisabled()
    await userEvent.click(screen.getByRole('checkbox'))
    await userEvent.click(save)
    await waitFor(() => expect(api.writes().map((w) => w.body)).toEqual([
      { provider_id: 'p', key: 'sk-test', confirmed: true, keep_others: true }, { provider_id: 'p' }]))
    expect(screen.queryByLabelText('Key')).not.toBeInTheDocument()
  })

  it('offers an own key beside the server’s, and removes one provider’s', async () => {
    const api = fakeApi({ ...off, 'GET /v1/ai': ai({ providers: [groq, openai], own_keys: [saved] }), 'DELETE /v1/ai/key?provider_id=p': undefined })
    await renderApp(<AiKeyAndApps />)
    expect(await screen.findByText('Groq is ready for everyone here.')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Add a key for Groq' })).toBeInTheDocument()
    expect(screen.getByText('Your key, saved on Dec 24')).toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: 'Remove your OpenAI key' }))
    await waitFor(() => expect(api.writes()[0].method).toBe('DELETE'))
  })

  it('keeps a saved key removable when own keys are off', async () => {
    fakeApi({ ...off, 'GET /v1/ai': ai({ providers: [groq, openai], own_keys: [saved], own_keys_allowed: false }) })
    await renderApp(<AiKeyAndApps />)
    expect(await screen.findByText(/turned own keys off/)).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Remove your OpenAI key' })).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /Add a key|Replace your/ })).not.toBeInTheDocument()
  })

  it('sets what new chats use', async () => {
    const api = fakeApi({ ...off, 'GET /v1/ai': ai({ providers: [groq, openai], own_keys: [saved], default: { provider_id: 'g', model: 'm' } }),
      'PUT /v1/ai/choice': undefined })
    await renderApp(<AiKeyAndApps />)
    await userEvent.click(await screen.findByRole('combobox', { name: 'Model' }))
    await userEvent.click(screen.getByRole('option', { name: 'm · OpenAI, your key' }))
    await waitFor(() => expect(api.writes()[0].body).toEqual({ provider_id: 'p', model: 'm', own_key: true }))
  })
})
