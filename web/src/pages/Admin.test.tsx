import { screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it, vi } from 'vitest'
import type { Instance, Me } from '../lib/api'
import { fakeApi } from '../test/fakeApi'
import { renderApp } from '../test/render'
import { UpdatingNotice } from '../components/UpdatingNotice'
import { settingsAt, SettingsScreen } from '../test/settings'

// The server restarting never comes back here: the notice stays.
vi.mock('../lib/restart', () => ({ waitForServer: () => new Promise(() => {}) }))

const admin: Me = {
  id: 'u1',
  profile: { username: 'admin', display_name: null, timezone: 'Asia/Ho_Chi_Minh', language: 'en', created_at: '2026-10-01T00:00:00Z',
    deletion_requested_at: null, is_admin: true, idle_sign_out_minutes: null },
}
const instance: Instance = { name: 'Nhà', server_version: '0.1.3', api_version: 1, signup: 'invite', setup_needed: false, account_purge: 'on' }

const jobs = [
  { name: 'purge', at_minute: null, timezone: null, default_minute: 1140, enabled: true, next_run_at: '2026-10-21T19:00:00Z',
    last_started_at: '2026-10-20T19:00:01Z', last_finished_at: '2026-10-20T19:00:02Z', last_result: 'done', last_detail: 'purged 0 accounts', run_requested_at: null, runs_within: '30s', running: false },
  { name: 'backup', at_minute: 150, timezone: 'Asia/Ho_Chi_Minh', default_minute: 1140, enabled: true, next_run_at: '2026-10-21T19:30:00Z',
    last_started_at: '2026-10-20T19:30:00Z', last_finished_at: '2026-10-20T19:30:09Z', last_result: 'failed', last_detail: 'backup failed: disk full', run_requested_at: null, runs_within: '30s', running: false },
  { name: 'rates', at_minute: null, timezone: null, default_minute: 1140, enabled: false, next_run_at: '2026-10-21T19:00:00Z',
    last_started_at: null, last_finished_at: null, last_result: null, last_detail: null, run_requested_at: null, runs_within: '30s', running: false },
  { name: 'recurring', at_minute: null, timezone: null, default_minute: 1140, enabled: false, next_run_at: '2026-10-21T19:00:00Z',
    last_started_at: null, last_finished_at: null, last_result: null, last_detail: null, run_requested_at: null, runs_within: '30s', running: false },
]

function server() {
  return fakeApi({
    'GET /v1/me': admin,
    'GET /v1/instance': instance,
    'PATCH /v1/admin/instance': undefined,
    'GET /v1/admin/update': { current_version: '0.1.3', latest_version: '0.1.3', release_url: null, changelog_url: null,
      update_available: false, updater: false, status: null },
    'GET /v1/admin/usage': { collecting: false, keep_days: 90, since: null, people: { accounts: 1, new_this_month: 0, today: 0, days_7: 0, days_30: 0 }, days: [], features: [], server: { books: 0, shared_books: 0 } },
    'GET /v1/admin/invites': [],
    'GET /v1/admin/users': [],
    'GET /v1/admin/jobs': jobs,
    'PATCH /v1/admin/jobs/backup': undefined,
    'PATCH /v1/admin/jobs/rates': undefined,
    'PATCH /v1/admin/jobs/purge': undefined,
    'POST /v1/admin/jobs/backup/run': undefined,
    'GET /v1/admin/restore': null,
    'GET /v1/admin/backups': [
      { name: 'waterflow-20261102T190000Z.dump', size: 2_500_000, taken_at: '2026-11-02T19:00:00Z' },
      { name: 'waterflow-20261101T190000Z.dump', size: 2_400_000, taken_at: '2026-11-01T19:00:00Z' }],
    'GET /v1/auth/two-factor': { enabled: false, recovery_codes_left: 0 },
  })
}
const pick = async (name: string | RegExp, option: string) => {
  await userEvent.click(await screen.findByRole('combobox', { name }))
  await userEvent.click(await screen.findByRole('option', { name: option }))
}
describe('the daily jobs on Server admin (waterflow#6)', () => {
  const row = async (name: string) => (await screen.findByText(name)).closest('li')!

  it("shows each job's time in the admin's timezone and how it last ran", async () => {
    server()
    await renderApp(<SettingsScreen />, { route: settingsAt('server/maintenance') })
    expect(await screen.findByText(/in your timezone \(Asia\/Ho_Chi_Minh\)/)).toBeInTheDocument()
    const purge = await row('Delete closed accounts and old sign-ins')
    expect(purge).toHaveTextContent('02:00')                       // JOBS_HOUR 19 UTC
    expect(purge).toHaveTextContent('Done 21 Oct 2026, 02:00')
    expect(purge).toHaveTextContent('purged 0 accounts')
    const backup = await row('Back up the database')
    expect(backup).toHaveTextContent('02:30')
    expect(backup).toHaveTextContent('Failed 21 Oct 2026, 02:30')
    expect(backup).toHaveTextContent('backup failed: disk full')
    const rates = await row('Update exchange rates')
    expect(rates).toHaveTextContent('Off: rates stay as they are')
    expect(rates).toHaveTextContent('Not run yet')
    const recurring = await row('Add recurring transactions')
    expect(recurring).toHaveTextContent("Off: they're added when it's back on")
    expect(screen.getAllByRole('switch')).toHaveLength(4)
  })

  it("says a run that stopped without finishing didn't finish, not the run before it", async () => {
    server()
    Object.assign(jobs[1], { last_started_at: '2026-10-21T19:30:00Z', last_result: 'done', last_detail: 'backed up to x.dump' })
    try {
      await renderApp(<SettingsScreen />, { route: settingsAt('server/maintenance') })
      const backup = await row('Back up the database')
      expect(backup).toHaveTextContent("Didn't finish (started 22 Oct 2026, 02:30)")
      expect(backup).not.toHaveTextContent('backed up to x.dump')
      expect(backup).not.toHaveTextContent('Done')
    } finally {
      Object.assign(jobs[1], { last_started_at: '2026-10-20T19:30:00Z', last_result: 'failed', last_detail: 'backup failed: disk full' })
    }
  })

  it('saves a new time, in the admin\'s timezone, and the rates back on, at once', async () => {
    const api = server()
    await renderApp(<SettingsScreen />, { route: settingsAt('server/maintenance') })
    await pick('Time of Back up the database', '03:00')
    await userEvent.click(screen.getByRole('switch', { name: 'Update exchange rates daily' }))
    await waitFor(() => expect(api.writes()).toHaveLength(2))
    expect(screen.queryByRole('button', { name: 'Save' })).toBeNull()
    expect(api.writes().map((c) => [c.path, c.body])).toEqual([
      ['/v1/admin/jobs/backup', { at_minute: 180, timezone: 'Asia/Ho_Chi_Minh' }],
      ['/v1/admin/jobs/rates', { enabled: true }],
    ])
  })
})

describe('downloading a backup (waterflow#136, #141)', () => {
  it('lists the backups and downloads one after the password', async () => {
    const api = server()
    api.routes['POST /v1/admin/backups/waterflow-20261102T190000Z.dump/download'] = ({ body }: { body: unknown }) =>
      (body as { password: string }).password === 'right password!'
        ? new Response('tar', { status: 200, headers: { 'Content-Disposition': 'attachment; filename="waterflow-20261102T190000Z.tar"' } })
        : new Response(JSON.stringify({ detail: 'invalid_credentials' }), { status: 401 })
    const saved: string[] = []
    globalThis.URL.createObjectURL = () => 'blob:x'
    globalThis.URL.revokeObjectURL = () => {}
    const click = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(function (this: HTMLAnchorElement) { saved.push(this.download) })
    await renderApp(<SettingsScreen />, { route: settingsAt('server/maintenance') })
    const section = (await screen.findByRole('heading', { name: 'Backups' })).closest('section')!
    const rows = await within(section).findAllByRole('listitem')
    expect(rows.map((r) => r.textContent)).toEqual([expect.stringContaining('3 Nov 2026, 02:00'), expect.stringContaining('2 Nov 2026, 02:00')])
    expect(rows[0]).toHaveTextContent('2.4 MB')
    await userEvent.click(within(rows[0]).getByRole('button', { name: 'Download' }))
    const dialog = await screen.findByRole('dialog')
    await userEvent.type(within(dialog).getByLabelText(/Your password/), 'wrong password!')
    await userEvent.click(within(dialog).getByRole('button', { name: 'Download' }))
    expect(await within(dialog).findByText('Wrong username or password.')).toBeInTheDocument()
    await userEvent.clear(within(dialog).getByLabelText(/Your password/))
    await userEvent.type(within(dialog).getByLabelText(/Your password/), 'right password!')
    await userEvent.click(within(dialog).getByRole('button', { name: 'Download' }))
    await waitFor(() => expect(saved).toEqual(['waterflow-20261102T190000Z.tar']))
    click.mockRestore()
  })

  it('restores one file, a .tar or a .dump, with no separate list', async () => {
    server()
    await renderApp(<SettingsScreen />, { route: settingsAt('server/maintenance') })
    const restore = (await screen.findByRole('heading', { name: 'Restore a backup' })).closest('section')!
    expect(within(restore).queryByLabelText('Backup file')).toBeNull()
    await userEvent.click(within(restore).getByRole('button', { name: 'Restore a backup…' }))
    expect(within(restore).queryByText(/Purged accounts list/)).toBeNull()
    expect(restore.querySelector('input[type=file]')).toHaveAttribute('accept', '.tar,.dump')
  })
})

describe('daily jobs on and off, and Run now (waterflow#140)', () => {
  const row = async (name: string) => (await screen.findByText(name)).closest('li')!

  it('turns a job off at once, with a warning for the backup and the purge', async () => {
    const api = server()
    const off = new Set<string>()
    for (const name of ['purge', 'backup']) api.routes[`PATCH /v1/admin/jobs/${name}`] = () => { off.add(name); return undefined }
    api.routes['GET /v1/admin/jobs'] = () => jobs.map((j) => off.has(j.name) ? { ...j, enabled: false } : j)
    await renderApp(<SettingsScreen />, { route: settingsAt('server/maintenance') })
    await userEvent.click(await screen.findByRole('switch', { name: 'Delete closed accounts and old sign-ins daily' }))
    expect(await screen.findByText(/Closed accounts won't be deleted after their 30 days/)).toBeInTheDocument()
    await userEvent.click(screen.getByRole('switch', { name: 'Back up the database daily' }))
    expect(await screen.findByText(/No backups: if this machine's disk fails, everything is lost/)).toBeInTheDocument()
    expect(api.writes().map((c) => [c.path, c.body])).toEqual([
      ['/v1/admin/jobs/purge', { enabled: false }], ['/v1/admin/jobs/backup', { enabled: false }]])
  })

  it("opens a job's time from the rest of its row, not from its switch or Run now", async () => {
    server()
    await renderApp(<SettingsScreen />, { route: settingsAt('server/maintenance') })
    await userEvent.click(await screen.findByText('Back up the database'))
    expect(await screen.findByRole('option', { name: '03:00' })).toBeInTheDocument()
    await userEvent.keyboard('{Escape}')
    await waitFor(() => expect(screen.queryByRole('option')).not.toBeInTheDocument())
    await userEvent.click(screen.getByRole('switch', { name: 'Back up the database daily' }))
    expect(screen.queryByRole('option')).not.toBeInTheDocument()
  })

  it('asks for a run now, then says it starts within the scheduler\'s look', async () => {
    const api = server()
    let asked = false
    api.routes['POST /v1/admin/jobs/backup/run'] = () => { asked = true; return undefined }
    api.routes['GET /v1/admin/jobs'] = () => jobs.map((j) => j.name === 'backup' && asked ? { ...j, run_requested_at: '2026-10-21T00:00:00Z' } : j)
    await renderApp(<SettingsScreen />, { route: settingsAt('server/maintenance') })
    const backup = await row('Back up the database')
    await userEvent.click(within(backup).getByRole('button', { name: 'Run now' }))
    await waitFor(() => expect(api.writes().map((c) => c.path)).toContain('/v1/admin/jobs/backup/run'))
    expect(await within(backup).findByText('Starting within 30 seconds…')).toBeInTheDocument()
  })
})

describe('updates on Server admin', () => {
  const update = (over: object) => ({
    current_version: '0.1.5', latest_version: '0.2.0', release_url: 'https://github.com/x/releases/tag/v0.2.0',
    changelog_url: 'https://waterflow.example/docs/changelog/', update_available: true, updater: true, status: null, ...over,
  })

  it("opens the changelog from What's new", async () => {
    const api = server()
    api.routes['GET /v1/admin/update'] = update({})
    await renderApp(<SettingsScreen />, { route: settingsAt('server/general') })
    expect(await screen.findByRole('link', { name: "What's new" })).toHaveAttribute('href', 'https://waterflow.example/docs/changelog/')
  })

  it('shows no commands to run while the server is up to date', async () => {
    server()
    await renderApp(<SettingsScreen />, { route: settingsAt('server/general') })
    expect(await screen.findByText('Server version 0.1.3 · newest 0.1.3')).toBeInTheDocument()
    expect(screen.queryByText(/docker compose up -d --build/)).not.toBeInTheDocument()
  })

  it('shows the commands when a new version is out and there is no helper', async () => {
    const api = server()
    api.routes['GET /v1/admin/update'] = update({ updater: false })
    await renderApp(<SettingsScreen />, { route: settingsAt('server/general') })
    expect(await screen.findByText(/docker compose up -d --build/)).toBeInTheDocument()
  })

  it('starts the update and shows the notice, though the server answers with no body', async () => {
    const api = server()
    api.routes['GET /v1/admin/update'] = update({})
    api.routes['POST /v1/admin/update'] = () => new Response(null, { status: 202 })
    await renderApp(<><UpdatingNotice /><SettingsScreen /></>, { route: settingsAt('server/general') })
    await userEvent.click(await screen.findByRole('button', { name: 'Update now' }))
    await userEvent.click(within(await screen.findByRole('dialog')).getByRole('button', { name: 'Update now' }))
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
    expect(screen.getAllByRole('alert').map((a) => a.textContent)).toEqual([expect.stringMatching(/^Updating to 0\.2\.0/)])
    expect(api.writes().map((c) => c.path)).toEqual(['/v1/admin/update'])
  })
})

describe('restoring a backup (waterflow#72)', () => {
  const section = async () => {
    const region = within(await screen.findByRole('region', { name: 'Restore a backup' }))
    const open = region.queryByRole('button', { name: 'Restore a backup…' })
    if (open) await userEvent.click(open)
    return region
  }

  it('asks for the file, the password and the confirmation, then waits for the server', async () => {
    const api = server()
    api.routes['POST /v1/admin/restore'] = new Response(null, { status: 202 })
    await renderApp(<SettingsScreen />, { route: settingsAt('server/maintenance') })
    const restore = await section()
    const button = restore.getByRole('button', { name: 'Restore' })
    expect(button).toBeDisabled()
    await userEvent.upload(restore.getByLabelText('Backup file'), new File(['dump'], 'waterflow-20261021T190000Z.dump'))
    expect(restore.getByText('waterflow-20261021T190000Z.dump')).toBeInTheDocument()
    await userEvent.type(restore.getByLabelText(/^Your password/), 'a long password')
    expect(button).toBeDisabled()
    await userEvent.click(restore.getByRole('checkbox', { name: /everything on this server will be replaced/ }))
    await userEvent.click(button)
    await waitFor(() => expect(api.writes()).toHaveLength(1))
    const sent = api.writes()[0]
    expect(sent.path).toBe('/v1/admin/restore')
    const form = sent.body as FormData
    expect((form.get('file') as File).name).toBe('waterflow-20261021T190000Z.dump')
    expect([form.get('password'), form.get('confirm'), form.get('code')]).toEqual(['a long password', 'true', null])
    expect(await screen.findByText(/^Restoring\. The server restarts/)).toBeInTheDocument()
  })

  it('asks for the two-step code when it is on', async () => {
    const api = server()
    api.routes['GET /v1/auth/two-factor'] = { enabled: true, recovery_codes_left: 10 }
    await renderApp(<SettingsScreen />, { route: settingsAt('server/maintenance') })
    const restore = await section()
    expect(await restore.findByLabelText(/^Two-step code/)).toBeInTheDocument()
  })

  it('shows how the last restore went', async () => {
    const api = server()
    api.routes['GET /v1/admin/restore'] = { status: 'failed', at: '2026-10-22T01:00:00Z', detail: 'pg_restore failed: disk full' }
    await renderApp(<SettingsScreen />, { route: settingsAt('server/maintenance') })
    const restore = await section()
    expect(await restore.findByText(/^Last restore: failed/)).toBeInTheDocument()
    expect(restore.getByText(/pg_restore failed: disk full/)).toBeInTheDocument()
  })
})
