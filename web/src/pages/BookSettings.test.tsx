import { screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it } from 'vitest'
import type { Book } from '../lib/api'
import { currencies, fakeApi } from '../test/fakeApi'
import { renderApp } from '../test/render'
import { settingsAt, SettingsScreen } from '../test/settings'

const book: Book = { id: 'b1', name: 'Personal', base_currency: 'VND', timezone: 'Asia/Ho_Chi_Minh', role: 'owner', archived_at: null, version: 1 }
const me = { id: 'u1', profile: { username: 'lan', display_name: null, timezone: 'Asia/Ho_Chi_Minh', language: 'en', is_admin: false } }

function server(patch: unknown) {
  return fakeApi({
    'GET /v1/currencies': currencies,
    'GET /v1/books': [book],
    'GET /v1/me': me,
    'GET /v1/books/b1/members': [],
    'GET /v1/books/b1/changes': { marker: 'm1' },
    'PATCH /v1/books/b1': patch,
  })
}
const name = () => screen.getByRole('textbox', { name: /^Book name/ })

describe('book settings once the book reloads with a new version (review #166)', () => {
  it('still says Saved.', async () => {
    server({ ...book, name: 'Home', version: 2 })
    const { rerender } = await renderApp(<SettingsScreen book={book} />, { route: settingsAt('book/general', book) })
    await screen.findByRole('textbox', { name: /^Book name/ })
    await userEvent.clear(name())
    await userEvent.type(name(), 'Home')
    await userEvent.click(screen.getByRole('button', { name: 'Save' }))
    expect(await screen.findByText('Saved.')).toBeInTheDocument()
    rerender(<SettingsScreen book={{ ...book, name: 'Home', version: 2 }} />)
    expect(screen.getByText('Saved.')).toBeInTheDocument()
  })

  it('after a 409 shows the book as it is now, and keeps saying why', async () => {
    server(new Response(JSON.stringify({ detail: 'conflict' }), { status: 409 }))
    const { rerender } = await renderApp(<SettingsScreen book={book} />, { route: settingsAt('book/general', book) })
    await screen.findByRole('textbox', { name: /^Book name/ })
    await userEvent.clear(name())
    await userEvent.type(name(), 'Mine')
    await userEvent.click(screen.getByRole('button', { name: 'Save' }))
    expect(await screen.findByText(/changed somewhere else/)).toBeInTheDocument()
    rerender(<SettingsScreen book={{ ...book, name: 'Theirs', version: 2 }} />)
    await waitFor(() => expect(name()).toHaveValue('Theirs'))
    expect(screen.getByText(/changed somewhere else/)).toBeInTheDocument()
  })
})

describe('members (review #166)', () => {
  it("names each member's role select after the member", async () => {
    fakeApi({
      'GET /v1/currencies': currencies,
      'GET /v1/books': [book],
    'GET /v1/me': me,
      'GET /v1/books/b1/members': [
        { user_id: 'u1', name: 'lan', display_name: null, role: 'owner', pending: false, me: true },
        { user_id: 'u2', name: 'bob', display_name: null, role: 'editor', pending: false, me: false },
      ],
    })
    await renderApp(<SettingsScreen book={book} />, { route: settingsAt('book/members', book) })
    expect(await screen.findByRole('combobox', { name: /bob/ })).toBeInTheDocument()
  })
})

describe('the look (review #166)', () => {
  it('has a page title like the other pages and 36 px controls in the member rows', async () => {
    fakeApi({
      'GET /v1/currencies': currencies,
      'GET /v1/books': [book],
    'GET /v1/me': me,
      'GET /v1/books/b1/members': [
        { user_id: 'u1', name: 'lan', display_name: null, role: 'owner', pending: false, me: true },
        { user_id: 'u2', name: 'bob', display_name: null, role: 'editor', pending: false, me: false },
      ],
    })
    await renderApp(<SettingsScreen book={book} />, { route: settingsAt('book/members', book) })
    expect(await screen.findByRole('heading', { level: 1, name: 'Members' })).toBeInTheDocument()
    await screen.findByRole('combobox', { name: /bob/ })
    expect(screen.getByRole('button', { name: 'Remove' })).toHaveStyle({ height: '36px' })
  })

  it('has one filled button on the general page', async () => {
    server(book)
    const { container } = await renderApp(<SettingsScreen book={book} />, { route: settingsAt('book/general', book) })
    await screen.findByRole('button', { name: 'Save' })
    expect(container.querySelectorAll('.MuiButton-contained.MuiButton-colorPrimary')).toHaveLength(1)
  })
})

describe('calendar link', () => {
  it('has its section for a viewer too', async () => {
    fakeApi({
      'GET /v1/currencies': currencies,
      'GET /v1/books': [book],
    'GET /v1/me': me,
      'GET /v1/books/b1/members': [],
      'GET /v1/books/b1/calendar-feed': null,
    })
    await renderApp(<SettingsScreen book={{ ...book, role: 'viewer' }} />, { route: settingsAt('book/calendar', book) })
    expect(await screen.findByText('Bills in your calendar')).toBeInTheDocument()
    expect(await screen.findByRole('button', { name: 'Turn on' })).toBeInTheDocument()
  })
})

describe('a calendar link turned on earlier', () => {
  it('says since when and offers to replace it, without the link', async () => {
    fakeApi({
      'GET /v1/currencies': currencies,
      'GET /v1/books': [book],
      'GET /v1/me': me,
      'GET /v1/books/b1/calendar-feed': { show_amounts: true, created_at: '2026-12-12T00:00:00Z', last_read_at: null },
    })
    await renderApp(<SettingsScreen book={book} />, { route: settingsAt('book/calendar', book) })
    expect(await screen.findByText(/^On\. Made on 12 Dec 2026.*not read yet\./)).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Replace link' })).toBeInTheDocument()
    expect(screen.queryByRole('textbox', { name: 'Calendar link' })).toBeNull()
  })
})

describe('a member action that fails', () => {
  it('says why beside Leave book, not under Invite someone', async () => {
    fakeApi({
      'GET /v1/currencies': currencies,
      'GET /v1/books': [book],
      'GET /v1/me': me,
      'GET /v1/books/b1/members': [{ user_id: 'u1', name: 'lan', display_name: null, role: 'owner', pending: false, me: true }],
      'DELETE /v1/books/b1/members/u1': new Response(JSON.stringify({ detail: 'owner_required' }), { status: 409 }),
    })
    await renderApp(<SettingsScreen book={book} />, { route: settingsAt('book/members', book) })
    await userEvent.click(await screen.findByRole('button', { name: 'Leave book' }))
    await userEvent.click(within(await screen.findByRole('dialog')).getByRole('button', { name: 'Leave book' }))
    const leave = await screen.findByRole('region', { name: 'Leave book' })
    expect(await within(leave).findByRole('alert')).toBeInTheDocument()
    expect(within(screen.getByRole('region', { name: 'Invite someone' })).queryByRole('alert')).toBeNull()
  })
})
