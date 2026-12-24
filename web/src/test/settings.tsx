import { Route, Routes } from 'react-router'
import type { Book } from '../lib/api'
import { Settings } from '../pages/Settings'

// oxlint-disable-next-line react/only-export-components -- test helpers
export const testBook: Book = { id: 'b1', name: 'Household', base_currency: 'VND', timezone: 'Asia/Ho_Chi_Minh', role: 'owner', version: 1,
  archived_at: null }

// The settings screen at a test's address. Render it at `settingsAt(page)`.
export function SettingsScreen({ book = testBook }: { book?: Book | null }) {
  return (
    <Routes>
      <Route path="/books/:bookId/settings/:group?/:page?" element={<Settings book={book ?? undefined} />} />
      <Route path="/settings/:group?/:page?" element={<Settings />} />
    </Routes>
  )
}
// oxlint-disable-next-line react/only-export-components -- test helpers
export const settingsAt = (page = '', book = testBook) => `/books/${book.id}/settings/${page}`.replace(/\/$/, '')
