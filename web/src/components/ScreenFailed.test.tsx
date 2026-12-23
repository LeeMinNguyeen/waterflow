import { render, screen } from '@testing-library/react'
import { expect, it, vi } from 'vitest'
import '../i18n'
import { ScreenFailed } from './ScreenFailed'

function Broken(): never {
  throw new Error('missing')
}

it('offers a reload when a screen does not load', () => {
  vi.spyOn(console, 'error').mockImplementation(() => {})
  render(<ScreenFailed><Broken /></ScreenFailed>)
  expect(screen.getByRole('button', { name: 'Reload' })).toBeInTheDocument()
  vi.restoreAllMocks()
})
