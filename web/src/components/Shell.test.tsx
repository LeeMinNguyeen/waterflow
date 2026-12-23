import { screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, describe, expect, it } from 'vitest'
import type { Book } from '../lib/api'
import { fakeApi } from '../test/fakeApi'
import { desktop, renderApp } from '../test/render'
import { resetReported } from '../lib/usage'
import { Shell } from './Shell'

const personal: Book = { id: 'b1', name: 'Personal', base_currency: 'VND', timezone: 'UTC', role: 'owner', archived_at: null, version: 1 }
const family: Book = { id: 'b2', name: 'Family', base_currency: 'VND', timezone: 'UTC', role: 'viewer', archived_at: null, version: 1 }

function server(admin = false) {
  return fakeApi({
    'GET /v1/instance': { server_version: '0.1.2' },
    'GET /v1/me': { id: 'u1', profile: { username: 'admin', is_admin: admin } },
    'GET /v1/books': [personal, family],
    'GET /v1/me/book-invites': [],
    'GET /v1/books/b1/changes': { marker: '1.1' },
    'POST /v1/usage': undefined,
  })
}
const page = (route = '/books/b1') => renderApp(<Shell book={personal}><p>page</p></Shell>, { route })

describe('phone layout (waterflow#28)', () => {
  it('puts the pages in a bar at the bottom, with the current one selected', async () => {
    server()
    await page('/books/b1/transactions')
    const bar = screen.getByRole('link', { name: 'Overview' }).parentElement!
    expect(within(bar).getAllByRole('link').map((a) => a.textContent)).toEqual(['Overview', 'Transactions', 'Accounts', 'Categories'])
    expect(within(bar).getByRole('button', { name: 'More' })).toBeInTheDocument()
    expect(screen.getByRole('link', { name: 'Transactions' })).toHaveClass('Mui-selected')
    await userEvent.click(screen.getByRole('link', { name: 'Accounts' }))
    expect(screen.getByTestId('where')).toHaveTextContent('/books/b1/accounts')
  })

  it("shows the book's name on top, which opens the books with your role in each", async () => {
    server()
    await page()
    expect(screen.queryByRole('combobox')).not.toBeInTheDocument()     // no dropdown on a phone
    await userEvent.click(screen.getByRole('button', { name: 'Switch book' }))
    const sheet = await screen.findByRole('presentation')
    expect(within(sheet).getByText('Personal')).toBeInTheDocument()
    expect(within(sheet).getByText('Viewer')).toBeInTheDocument()
    expect(within(sheet).getByText('New book')).toBeInTheDocument()
    await userEvent.click(within(sheet).getByText('Family'))
    expect(screen.getByTestId('where')).toHaveTextContent('/books/b2')
  })

  it('keeps the rest under More: book settings, profile, sign out, and server admin for the admin', async () => {
    server(false)
    await page()
    await userEvent.click(screen.getByRole('button', { name: 'More' }))
    const sheet = await screen.findByRole('presentation')
    expect(within(sheet).getAllByRole('button').map((b) => b.textContent)).toEqual(['Recurring', 'People', 'Assistant', 'Book settings', 'Profile and security', 'Sign out'])
    await userEvent.click(within(sheet).getByRole('button', { name: 'People' }))
    expect(screen.getByTestId('where')).toHaveTextContent('/books/b1/people')
  })

  it('shows Server admin under More to the admin', async () => {
    server(true)
    await page()
    await screen.findByRole('button', { name: 'More' })
    await new Promise((r) => setTimeout(r, 20)) // /v1/me answers
    await userEvent.click(screen.getByRole('button', { name: 'More' }))
    const sheet = await screen.findByRole('presentation')
    expect(within(sheet).getByText('Server admin')).toBeInTheDocument()
  })
})

describe('desktop (waterflow#22)', () => {
  afterEach(() => desktop(false))

  it('keeps the sidebar with the book dropdown, one shade darker than the page', async () => {
    desktop(true)
    server()
    await page()
    expect(screen.getByRole('combobox', { name: 'Switch book' })).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'More' })).not.toBeInTheDocument()
    const paper = document.querySelector('.MuiDrawer-paper')!
    expect(getComputedStyle(paper).backgroundColor).toBe('rgb(245, 245, 243)') // on a white page
  })

  it('lists People after Accounts (waterflow#68)', async () => {
    desktop(true)
    server()
    await page()
    const nav = screen.getByRole('link', { name: 'Overview' }).closest('ul')!
    expect(within(nav).getAllByRole('link').map((a) => a.textContent).slice(0, 6)).toEqual(['Overview', 'Transactions', 'Recurring', 'Accounts', 'People', 'Categories'])
    expect(within(nav).getByRole('link', { name: 'People' })).toHaveAttribute('href', '/books/b1/people')
  })

  it('lists Recurring right after Transactions (waterflow#106)', async () => {
    desktop(true)
    server()
    await page()
    const nav = screen.getByRole('link', { name: 'Overview' }).closest('ul')!
    const links = within(nav).getAllByRole('link')
    expect(links.map((a) => a.textContent).indexOf('Recurring')).toBe(links.map((a) => a.textContent).indexOf('Transactions') + 1)
    expect(within(nav).getByRole('link', { name: 'Recurring' })).toHaveAttribute('href', '/books/b1/recurring')
  })

  it('shows each page with its icon (waterflow#148)', async () => {
    desktop(true)
    server()
    await page()
    const nav = screen.getByRole('link', { name: 'Overview' }).closest('ul')!
    for (const link of within(nav).getAllByRole('link')) expect(link.querySelector('svg')).not.toBeNull()
  })

  it("shows the server's version next to the app's name", async () => {
    desktop(true)
    server()
    await page()
    expect(await screen.findByTitle('Server version 0.1.2')).toHaveTextContent('v0.1.2')
  })

  it('darkens the sidebar in dark mode too', async () => {
    desktop(true, { dark: true })
    server()
    await page()
    const paper = document.querySelector('.MuiDrawer-paper')!
    expect(getComputedStyle(paper).backgroundColor).toBe('rgb(12, 12, 14)') // on #121214
  })
})

describe('hiding amounts (waterflow#104)', () => {
  afterEach(() => {
    localStorage.clear()
    desktop(false)
  })

  it('has an eye button on a phone that hides and shows amounts, remembered by this browser', async () => {
    server()
    const { unmount } = await page()
    await userEvent.click(screen.getByRole('button', { name: 'Hide amounts' }))
    expect(screen.getByRole('button', { name: 'Show amounts' })).toBeInTheDocument()
    expect(localStorage.getItem('waterflow.hideAmounts')).toBe('1')
    unmount()
    await page()
    await userEvent.click(screen.getByRole('button', { name: 'Show amounts' }))
    expect(screen.getByRole('button', { name: 'Hide amounts' })).toBeInTheDocument()
    expect(localStorage.getItem('waterflow.hideAmounts')).toBeNull()
  })

  it('has it in the sidebar on a desktop', async () => {
    desktop(true)
    server()
    await page()
    expect(screen.getByRole('button', { name: 'Hide amounts' })).toBeInTheDocument()
  })
})

describe('reporting how the app is used (waterflow#229)', () => {
  beforeEach(() => resetReported())
  const usage = (stats?: 'on' | 'off') => fakeApi({
    'GET /v1/instance': { server_version: '0.6.0', ...(stats && { usage_stats: stats }) },
    'GET /v1/me': { id: 'u1', profile: { username: 'admin', is_admin: false } },
    'GET /v1/books': [personal],
    'GET /v1/me/book-invites': [],
    'GET /v1/books/b1/changes': { marker: '1.1' },
    'POST /v1/usage': undefined,
  })
  const reported = (api: ReturnType<typeof fakeApi>) => api.calls.filter((c) => c.path === '/v1/usage').map((c) => (c.body as { feature: string }).feature)

  it('tells the server the layout and appearance once each when numbers are on', async () => {
    desktop(false)
    const api = usage('on')
    await page()
    await waitFor(() => expect(reported(api).sort()).toEqual(['appearance_light', 'layout_phone']))
  })

  it('reports a desktop in dark mode', async () => {
    desktop(true, { dark: true })
    const api = usage('on')
    await page()
    await waitFor(() => expect(reported(api).sort()).toEqual(['appearance_dark', 'layout_desktop']))
    desktop(false)
  })

  it('reports hiding amounts when it is turned on', async () => {
    desktop(true)
    const api = usage('on')
    await page()
    await waitFor(() => expect(reported(api)).toContain('layout_desktop'))
    expect(reported(api)).not.toContain('hide_amounts')
    await userEvent.click(screen.getByRole('button', { name: 'Hide amounts' }))
    await waitFor(() => expect(reported(api)).toContain('hide_amounts'))
    desktop(false)
  })

  it.each([['off' as const], [undefined]])('reports nothing when numbers are %s', async (stats) => {
    desktop(false)
    const api = usage(stats)
    await page()
    await screen.findByText('page')
    await waitFor(() => expect(api.calls.some((c) => c.path === '/v1/instance')).toBe(true))
    await new Promise((r) => setTimeout(r, 50))
    expect(reported(api)).toEqual([])
  })
})
