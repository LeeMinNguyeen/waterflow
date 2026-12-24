import { screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it } from 'vitest'
import { fakeApi } from '../test/fakeApi'
import { renderApp } from '../test/render'
import { AiKeyAndApps } from './AiKeyAndApps'

const openai = { id: 'p', name: 'OpenAI', base_url: 'https://api.openai.com/v1', model: 'm' }
const ai = (over: object = {}) => ({ providers: [openai], server: null, own_key: null, monthly_limit: 100, ...over })
const off = { 'GET /v1/me/mcp': { on: false, address: '', guide_url: null, books: [], connections: [] } }

describe('AI key and apps', () => {
  it('saves a key only once the warning is ticked, and empties the box', async () => {
    const api = fakeApi({ ...off, 'GET /v1/ai': ai(), 'PUT /v1/ai/key': undefined })
    await renderApp(<AiKeyAndApps />)
    const key = await screen.findByLabelText('Key')
    await userEvent.type(key, 'sk-test')
    const save = screen.getByRole('button', { name: 'Save key' })
    expect(save).toBeDisabled()
    await userEvent.click(screen.getByRole('checkbox'))
    await userEvent.click(save)
    await waitFor(() => expect(api.writes()[0].body).toEqual({ provider_id: 'p', key: 'sk-test', confirmed: true }))
    await waitFor(() => expect(key).toHaveValue(''))
  })

  it('shows a saved key without the key, and removes it', async () => {
    const api = fakeApi({ ...off, 'GET /v1/ai': ai({ own_key: { provider_id: 'p', usable: true } }), 'DELETE /v1/ai/key': undefined })
    await renderApp(<AiKeyAndApps />)
    expect(await screen.findByText('Your own key · api.openai.com')).toBeInTheDocument()
    expect(screen.queryByLabelText('Key')).not.toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: 'Remove' }))
    await waitFor(() => expect(api.writes()[0].method).toBe('DELETE'))
  })

  it('offers no key of one’s own while the server’s is used', async () => {
    const server = { provider_id: 'p', has_key: true, usable: true, monthly_limit: 100 }
    fakeApi({ ...off, 'GET /v1/ai': ai({ server, own_key: { provider_id: 'p', usable: true } }) })
    await renderApp(<AiKeyAndApps />)
    expect(await screen.findByText('The server’s key is used, so you don’t need one.')).toBeInTheDocument()
    expect(screen.getByText('Your own key is still saved, but not used')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Replace' })).not.toBeInTheDocument()
  })

  it('asks for a key that can’t be read again', async () => {
    fakeApi({ ...off, 'GET /v1/ai': ai({ own_key: { provider_id: 'p', usable: false } }) })
    await renderApp(<AiKeyAndApps />)
    await userEvent.click(await screen.findByRole('button', { name: 'Enter the key again' }))
    expect(screen.getByLabelText('Key')).toBeInTheDocument()
  })

  it('never carries a typed key and its tick to another provider', async () => {
    const local = { id: 'a', name: 'Another', base_url: 'https://other.example/v1', model: 'm' }
    let providers = [openai]
    fakeApi({ ...off, 'GET /v1/ai': () => ai({ providers }) })
    await renderApp(<AiKeyAndApps />)
    await userEvent.type(await screen.findByLabelText('Key'), 'sk-test')
    await userEvent.click(screen.getByRole('checkbox'))
    providers = [local]
    window.dispatchEvent(new Event('visibilitychange'))
    expect(await screen.findByText(/Goes to other.example/)).toBeInTheDocument()
    expect(screen.getByLabelText('Key')).toHaveValue('')
    expect(screen.getByRole('checkbox')).not.toBeChecked()
  })

  it('warns when the server’s key can’t be read', async () => {
    const server = { provider_id: 'p', has_key: true, usable: false, monthly_limit: 100 }
    fakeApi({ ...off, 'GET /v1/ai': ai({ server }) })
    await renderApp(<AiKeyAndApps />)
    expect(await screen.findByText(/An admin needs to save it again/)).toBeInTheDocument()
  })

  it('says when no provider has been added', async () => {
    fakeApi({ ...off, 'GET /v1/ai': ai({ providers: [] }) })
    await renderApp(<AiKeyAndApps />)
    expect(await screen.findByText(/An admin needs to add an AI provider first/)).toBeInTheDocument()
  })
})
