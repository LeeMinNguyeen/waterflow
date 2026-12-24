import { screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it, vi } from 'vitest'
import type { Book } from '../lib/api'
import { fakeApi } from '../test/fakeApi'
import { renderApp } from '../test/render'
import { CalendarLink } from './CalendarLink'

const book: Book = { id: 'b1', name: 'Personal', base_currency: 'VND', timezone: 'Asia/Ho_Chi_Minh', role: 'owner', archived_at: null, version: 1 }
const feed = { show_amounts: false, created_at: '2026-11-10T08:30:00Z', last_read_at: null }
const made = (token: string) => ({ ...feed, token, path: `/v1/calendar/${token}.ics` })
const link = (token: string) => `${window.location.origin}/v1/calendar/${token}.ics`

let written: string[] = []
function clipboard() {
  written = []
  Object.defineProperty(navigator, 'clipboard', { configurable: true, value: { writeText: vi.fn(async (s: string) => void written.push(s)) } })
}
afterEach(() => vi.restoreAllMocks())

describe('Bills in your calendar', () => {
  it('turns on, shows the link once, copies it and offers the calendar app link', async () => {
    clipboard()
    const api = fakeApi({ 'GET /v1/books/b1/calendar-feed': null, 'POST /v1/books/b1/calendar-feed': () => ({ ...made('tok1') }) })
    await renderApp(<CalendarLink book={book} />)
    expect(await screen.findByText('Bills in your calendar')).toBeInTheDocument()
    await userEvent.click(await screen.findByRole('button', { name: 'Turn on' }))
    const field = await screen.findByRole('textbox', { name: 'Calendar link' })
    expect(field).toHaveValue(link('tok1'))
    expect(field).toHaveAttribute('readonly')
    expect(api.writes().map((c) => `${c.method} ${c.path}`)).toEqual(['POST /v1/books/b1/calendar-feed'])
    await userEvent.click(screen.getByRole('button', { name: 'Copy' }))
    await waitFor(() => expect(written).toEqual([link('tok1')]))
    expect(await screen.findByText('Copied')).toBeInTheDocument()
    expect(screen.getByRole('link', { name: 'Open in calendar app' })).toHaveAttribute('href', `webcal://${window.location.host}/v1/calendar/tok1.ics`)
    expect(screen.getByText(/shown only this once/)).toBeInTheDocument()
    expect(screen.getByText(/Other calendars, From URL/)).toBeInTheDocument()
  })

  it('when on without the token, says when it was made and read; replacing confirms and shows the new link', async () => {
    const api = fakeApi({
      'GET /v1/books/b1/calendar-feed': { ...feed, last_read_at: '2026-11-12T10:00:00Z' },
      'POST /v1/books/b1/calendar-feed': () => made('tok2'),
    })
    await renderApp(<CalendarLink book={book} />)
    expect(await screen.findByText(/^On\. Made on/)).toBeInTheDocument()
    expect(screen.getByText(/last read /)).toBeInTheDocument()
    expect(screen.queryByRole('textbox', { name: 'Calendar link' })).not.toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: 'Replace link' }))
    const dialog = await screen.findByRole('dialog')
    expect(within(dialog).getByText(/old link stops working/)).toBeInTheDocument()
    expect(api.writes()).toEqual([])
    await userEvent.click(within(dialog).getByRole('button', { name: 'Replace link' }))
    expect(await screen.findByRole('textbox', { name: 'Calendar link' })).toHaveValue(link('tok2'))
  })

  it('says Not read yet', async () => {
    fakeApi({ 'GET /v1/books/b1/calendar-feed': feed })
    await renderApp(<CalendarLink book={book} />)
    expect(await screen.findByText(/not read yet/)).toBeInTheDocument()
  })

  it('turns off after a confirm', async () => {
    const api = fakeApi({ 'GET /v1/books/b1/calendar-feed': feed, 'DELETE /v1/books/b1/calendar-feed': undefined })
    await renderApp(<CalendarLink book={book} />)
    await userEvent.click(await screen.findByRole('button', { name: 'Turn off' }))
    const dialog = await screen.findByRole('dialog')
    expect(api.writes()).toEqual([])
    await userEvent.click(within(dialog).getByRole('button', { name: 'Turn off' }))
    await waitFor(() => expect(api.writes().map((c) => `${c.method} ${c.path}`)).toEqual(['DELETE /v1/books/b1/calendar-feed']))
  })

  it('patches Show amounts', async () => {
    const api = fakeApi({
      'GET /v1/books/b1/calendar-feed': feed,
      'PATCH /v1/books/b1/calendar-feed': { ...feed, show_amounts: true },
    })
    await renderApp(<CalendarLink book={book} />)
    const toggle = await screen.findByRole('switch', { name: 'Show amounts' })
    expect(toggle).not.toBeChecked()
    expect(screen.getByText('Off: names and dates only')).toBeInTheDocument()
    await userEvent.click(toggle)
    await waitFor(() => expect(api.writes().map((c) => c.body)).toEqual([{ show_amounts: true }]))
  })

  it('works for a viewer', async () => {
    const api = fakeApi({ 'GET /v1/books/b1/calendar-feed': null, 'POST /v1/books/b1/calendar-feed': made('tok3') })
    await renderApp(<CalendarLink book={{ ...book, role: 'viewer' }} />)
    await userEvent.click(await screen.findByRole('button', { name: 'Turn on' }))
    expect(await screen.findByRole('textbox', { name: 'Calendar link' })).toHaveValue(link('tok3'))
    expect(api.writes()).toHaveLength(1)
  })

  it('shows an error', async () => {
    fakeApi({
      'GET /v1/books/b1/calendar-feed': null,
      'POST /v1/books/b1/calendar-feed': new Response(JSON.stringify({ detail: 'forbidden' }), { status: 403 }),
    })
    await renderApp(<CalendarLink book={book} />)
    await userEvent.click(await screen.findByRole('button', { name: 'Turn on' }))
    expect(await screen.findByText("You don't have permission to do this.")).toBeInTheDocument()
  })

  it("doesn't show the token again after the section remounts, and never keeps it in the cache or storage", async () => {
    fakeApi({ 'GET /v1/books/b1/calendar-feed': null, 'POST /v1/books/b1/calendar-feed': made('secret9') })
    const first = await renderApp(<CalendarLink book={book} />)
    await userEvent.click(await screen.findByRole('button', { name: 'Turn on' }))
    await screen.findByRole('textbox', { name: 'Calendar link' })
    expect(JSON.stringify(localStorage)).not.toContain('secret9')
    first.unmount()
    fakeApi({ 'GET /v1/books/b1/calendar-feed': feed })
    await renderApp(<CalendarLink book={book} />)
    expect(await screen.findByText(/^On\. Made on/)).toBeInTheDocument()
    expect(screen.queryByDisplayValue(/secret9/)).not.toBeInTheDocument()
  })
})
