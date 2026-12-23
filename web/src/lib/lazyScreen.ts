import { lazy, type ComponentType } from 'react'
import { api } from './api'

const KEY = 'waterflow.reloadedAt'

// After an update, a page still open asks for screens by the names of the build before, which the server no longer
// has. A reload fetches the new ones: only while the server answers, or the page would be replaced by the browser's
// own error, and once a minute at most.
export async function loadOrReload<T>(load: () => Promise<T>, reload: () => void = () => window.location.reload()) {
  try {
    return await load()
  } catch (error) {
    const recently = Date.now() - Number(sessionStorage.getItem(KEY) ?? 0) < 60_000
    if (recently || !(await api('/v1/health').then(() => true, () => false))) throw error
    sessionStorage.setItem(KEY, String(Date.now()))
    reload()
    return new Promise<never>(() => {})
  }
}

export const lazyScreen = (load: () => Promise<ComponentType>) =>
  lazy(async () => ({ default: await loadOrReload(load) }))
