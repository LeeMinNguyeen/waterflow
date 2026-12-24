import { screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it } from 'vitest'
import type { Me } from '../lib/api'
import { fakeApi } from '../test/fakeApi'
import { desktop, renderApp } from '../test/render'
import { settingsAt, SettingsScreen, testBook } from '../test/settings'

const me = (is_admin: boolean): Me => ({ id: 'u1', profile: { username: 'lan', display_name: null, timezone: 'Asia/Ho_Chi_Minh', language: 'en',
  created_at: '2026-10-01T00:00:00Z', deletion_requested_at: null, is_admin, idle_sign_out_minutes: null } })
const server = (is_admin: boolean, mcpOn = true) => fakeApi({
  'GET /v1/me': me(is_admin),
  'GET /v1/me/mcp': { on: mcpOn, books: [], connections: [], address: 'https://x.example/v1/mcp', guide_url: null },
  'GET /v1/currencies': [],
  'GET /v1/books/b1/members': [],
})
const rows = (name: string) => within(screen.getByRole('list', { name })).getAllByRole('link').map((a) => a.textContent)
const menu = async () => { await screen.findByRole('list', { name: 'You' }); await screen.findByRole('link', { name: 'AI key and apps' }) }

describe('the settings menu', () => {
  afterEach(() => desktop(false))

  it("has the user's, the book's and the server's pages for an admin who owns the book", async () => {
    server(true)
    await renderApp(<SettingsScreen />, { route: settingsAt() })
    await menu()
    expect(rows('You')).toEqual(['Profile', 'Security', 'AI key and apps', 'Your data'])
    expect(rows('Household')).toEqual(['General', 'Members', 'Calendar', 'AI access'])
    expect(rows('Server')).toEqual(['General', 'People', 'Maintenance', 'AI providers', 'Usage'])
  })

  it('has no server pages or book AI page for a viewer who is not an admin, and keeps the key page while AI apps are off', async () => {
    server(false, false)
    await renderApp(<SettingsScreen book={{ ...testBook, role: 'viewer' }} />, { route: settingsAt() })
    await screen.findByRole('list', { name: 'You' })
    expect(rows('You')).toEqual(['Profile', 'Security', 'AI key and apps', 'Your data'])
    expect(rows('Household')).toEqual(['General', 'Members', 'Calendar'])
    expect(screen.queryByRole('list', { name: 'Server' })).not.toBeInTheDocument()
  })

  it('keeps the book AI page for an owner while AI apps are off, for the Assistant switch', async () => {
    server(false, false)
    await renderApp(<SettingsScreen />, { route: settingsAt() })
    await screen.findByRole('list', { name: 'You' })
    expect(rows('Household')).toEqual(['General', 'Members', 'Calendar', 'AI access'])
  })

  it('opens one page on a phone, with a way back to the menu', async () => {
    server(true)
    await renderApp(<SettingsScreen />, { route: settingsAt() })
    await menu()
    await userEvent.click(within(screen.getByRole('list', { name: 'Household' })).getByRole('link', { name: 'Members' }))
    expect(screen.getByRole('heading', { level: 1, name: 'Members' })).toBeInTheDocument()
    expect(screen.queryByRole('list', { name: 'You' })).not.toBeInTheDocument()
    await userEvent.click(screen.getByRole('link', { name: 'Settings / Household' }))
    expect(screen.getByTestId('where').textContent).toBe('/books/b1/settings')
  })

  it('keeps the menu beside the page on a desktop, starting on Profile', async () => {
    desktop(true)
    server(true)
    await renderApp(<SettingsScreen />, { route: settingsAt() })
    expect(await screen.findByRole('textbox', { name: 'Username' })).toBeInTheDocument()
    expect(screen.getByTestId('where').textContent).toBe('/books/b1/settings/you/profile')
    expect(screen.getByRole('link', { name: 'Profile' })).toHaveClass('Mui-selected')
    expect(screen.getByRole('list', { name: 'Server' })).toBeInTheDocument()
  })

  it('keeps someone who is not an admin off the server pages', async () => {
    server(false)
    await renderApp(<SettingsScreen />, { route: settingsAt('server/people') })
    expect(await screen.findByText('Only this server\'s admin can do this.')).toBeInTheDocument()
  })

  it('has only You and Server with no book', async () => {
    server(true)
    await renderApp(<SettingsScreen />, { route: '/settings' })
    await menu()
    expect(screen.getAllByRole('list').map((l) => l.getAttribute('aria-labelledby') && l.previousElementSibling?.textContent)).toEqual(['You', 'Server'])
    expect(screen.getByRole('link', { name: 'Security' })).toHaveAttribute('href', '/settings/you/security')
  })
})
