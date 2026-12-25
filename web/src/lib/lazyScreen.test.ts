import { afterEach, expect, it, vi } from 'vitest'
import { loadOrReload } from './lazyScreen'

afterEach(() => {
  vi.unstubAllGlobals()
  sessionStorage.clear()
})

const missing = () => Promise.reject(new Error('missing'))

it('reloads once when a screen of an earlier build is missing', async () => {
  vi.stubGlobal('fetch', vi.fn(async () => new Response('{"ok": true}')))
  const reload = vi.fn()
  void loadOrReload(missing, reload)
  await vi.waitFor(() => expect(reload).toHaveBeenCalledTimes(1))
  await expect(loadOrReload(missing, reload)).rejects.toThrow('missing')
  expect(reload).toHaveBeenCalledTimes(1)
})

it('keeps the page when the server does not answer', async () => {
  vi.stubGlobal('fetch', vi.fn(async () => Promise.reject(new TypeError('offline'))))
  const reload = vi.fn()
  await expect(loadOrReload(missing, reload)).rejects.toThrow('missing')
  expect(reload).not.toHaveBeenCalled()
})
