import { expect, it, vi } from 'vitest'
import { reloadOldBuild } from './reloadOldBuild'

it('reloads once when a screen of an earlier build is missing', () => {
  const reload = vi.fn()
  reloadOldBuild(reload)
  const missing = () => window.dispatchEvent(new Event('vite:preloadError', { cancelable: true }))
  missing()
  missing()
  expect(reload).toHaveBeenCalledTimes(1)
})
