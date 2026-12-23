// node scripts/cloud/browser-check.mjs [out-dir] [page under the book, e.g. /transactions]
// Against `app.sh start`: signs in through the form, then screenshots the page at 1280 and 390 px, light and dark,
// in both languages. Fails on a page or console error, a failed request to the API or sideways scrolling.
import { mkdirSync, readFileSync } from 'node:fs'
import { createRequire } from 'node:module'

// the cloud image's Playwright and Chromium, not a dependency of web/
const { chromium } = createRequire('/opt/node-tools/node_modules/')('playwright')

const state = `${process.env.WF_HOME ?? '/opt/waterflow-dev'}/state`
const read = (name) => readFileSync(`${state}/${name}`, 'utf8')
const base = 'http://127.0.0.1:8000'
const out = process.argv[2] ?? `${state}/screenshots`
const sub = process.argv[3] ?? ''
const offset = /^-(\d+)d$/.exec(read('faketime'))
mkdirSync(out, { recursive: true })

const token = read('admin.token')
const api = async (path, init = {}) => {
  const headers = { authorization: `Bearer ${token}`, 'content-type': 'application/json' }
  const response = await fetch(base + path, { ...init, headers })
  if (!response.ok) throw new Error(`${path}: ${response.status}`)
  return response.json()
}
const books = await api('/v1/books')
const book = books.find((b) => b.name === 'Cá nhân') ?? books[0]
const before = (await api('/v1/me')).profile.language
const problems = []
const browser = await chromium.launch()

const open = async (options, name, signedIn) => {
  const context = await browser.newContext({ timezoneId: 'Asia/Ho_Chi_Minh', ...options })
  if (offset) await context.clock.install({ time: new Date(Date.now() - offset[1] * 86400e3) })
  if (signedIn) await context.addInitScript((t) => localStorage.setItem('waterflow.session', t), token)
  const page = await context.newPage()
  page.on('pageerror', (e) => problems.push(`${name}: ${e.message}`))
  page.on('console', (m) => m.type() === 'error' && problems.push(`${name}: ${m.text()}`))
  page.on('response', (r) => r.url().includes('/v1/') && r.status() >= 400 && problems.push(`${name}: ${r.status()} ${r.url()}`))
  return page
}

await api('/v1/me', { method: 'PATCH', body: JSON.stringify({ language: 'en' }) })
const form = await open({ viewport: { width: 1280, height: 880 } }, 'sign-in', false)
await form.goto(base, { waitUntil: 'networkidle' })
await form.locator('input[name=username]').fill('admin')
await form.locator('input[name=password]').fill(read('admin.password'))
await form.locator('button[type=submit]').click()
await form.locator('input[name=password]').waitFor({ state: 'detached' })
await form.context().close()

let shots = 0
for (const language of ['en', 'vi']) {
  await api('/v1/me', { method: 'PATCH', body: JSON.stringify({ language }) })
  for (const [width, height] of [[1280, 880], [390, 844]]) {
    for (const colorScheme of ['light', 'dark']) {
      const name = `${language}-${width}-${colorScheme}`
      const page = await open({ viewport: { width, height }, colorScheme, hasTouch: width < 600 }, name, true)
      await page.goto(`${base}/books/${book.id}${sub}`, { waitUntil: 'networkidle' })
      await page.locator('main').waitFor()
      const wide = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth)
      if (wide > 0) problems.push(`${name}: scrolls sideways by ${wide}px`)
      await page.screenshot({ path: `${out}/${name}.png` })
      shots += 1
      await page.context().close()
    }
  }
}
await api('/v1/me', { method: 'PATCH', body: JSON.stringify({ language: before }) })
await browser.close()

for (const problem of problems) console.log(problem)
console.log(`sign-in through the form and ${shots} screenshots in ${out}: ${problems.length} problem(s)`)
process.exit(problems.length ? 1 : 0)
