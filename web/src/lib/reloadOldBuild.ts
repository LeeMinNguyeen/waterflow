// After an update, a page still open asks for screens by the names of the build before, which the server no longer
// has. A reload fetches the new ones; once a minute at most, so a server that fails for another reason isn't looped on.
const KEY = 'waterflow.reloadedAt'

export function reloadOldBuild(reload: () => void = () => window.location.reload()) {
  window.addEventListener('vite:preloadError', (event) => {
    if (Date.now() - Number(sessionStorage.getItem(KEY) ?? 0) < 60_000) return
    sessionStorage.setItem(KEY, String(Date.now()))
    event.preventDefault()
    reload()
  })
}
