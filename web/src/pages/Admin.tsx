import Alert from '@mui/material/Alert'
import Box from '@mui/material/Box'
import Button from '@mui/material/Button'
import Chip from '@mui/material/Chip'
import Dialog from '@mui/material/Dialog'
import DialogContent from '@mui/material/DialogContent'
import DialogContentText from '@mui/material/DialogContentText'
import DialogTitle from '@mui/material/DialogTitle'
import Checkbox from '@mui/material/Checkbox'
import FormControlLabel from '@mui/material/FormControlLabel'
import MenuItem from '@mui/material/MenuItem'
import Stack from '@mui/material/Stack'
import Switch from '@mui/material/Switch'
import Tab from '@mui/material/Tab'
import Table from '@mui/material/Table'
import TableBody from '@mui/material/TableBody'
import TableCell from '@mui/material/TableCell'
import TableHead from '@mui/material/TableHead'
import TableRow from '@mui/material/TableRow'
import Tabs from '@mui/material/Tabs'
import TextField from '@mui/material/TextField'
import Typography from '@mui/material/Typography'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { useState, type FormEvent } from 'react'
import { useTranslation } from 'react-i18next'
import { useSearchParams } from 'react-router'
import { ServerAiApps } from '../components/McpSwitches'
import { FormSection, PageHeader } from '../components/Page'
import { useErrorText } from '../components/errors'
import { currentLanguage } from '../i18n'
import { api, download, send, upload, type RestoreStatus } from '../lib/api'
import { waitForServer } from '../lib/restart'
import { session } from '../auth/session'
import { FileField } from '../components/FileField'
import { keys, useInstance, useMe } from '../lib/queries'
import { updating, useUpdating, type UpdateInfo } from '../lib/updating'
import { DialogFooter } from '../components/DialogFooter'
import { copyText } from '../lib/clipboard'
import { useToast } from '../lib/toast'
import { AdminUsage } from './AdminUsage'

type AdminUser = {
  id: string; username: string; display_name: string | null; is_admin: boolean; created_at: string
  disabled_at: string | null; deletion_requested_at: string | null; last_seen_at: string | null; two_factor: boolean
}
type Invite = {
  id: string; note: string | null; created_at: string; expires_at: string
  used_by_username: string | null; used_at: string | null; revoked_at: string | null
}
type CreatedInvite = { id: string; code: string; expires_at: string; link: string | null; qr: string | null }
type JobName = 'purge' | 'recurring' | 'backup' | 'rates'
type Job = {
  name: JobName; at_minute: number | null; timezone: string | null; default_minute: number; enabled: boolean
  next_run_at: string; last_started_at: string | null; last_finished_at: string | null
  last_result: 'done' | 'failed' | null; last_detail: string | null
  run_requested_at: string | null; runs_within: '30s' | '1h'; running: boolean
}
const asked = (job: Job) => !!job.run_requested_at && (!job.last_started_at || Date.parse(job.run_requested_at) > Date.parse(job.last_started_at))

const when = (iso: string | null) =>
  iso ? new Intl.DateTimeFormat(currentLanguage() === 'vi' ? 'vi-VN' : 'en-GB', { dateStyle: 'medium', timeStyle: 'short' }).format(new Date(iso)) : ''

// Something shown once (an invite or a reset link): copy it, or show the QR code.
function ShowOnce({ title, body, link, qr, code, onClose }: {
  title: string; body: string; link: string; qr?: string | null; code?: string; onClose: () => void
}) {
  const { t } = useTranslation()
  const toast = useToast()
  return (
    <Dialog open onClose={onClose} fullWidth maxWidth="xs">
      <DialogTitle>{title}</DialogTitle>
      <DialogContent>
        <Stack spacing={2} sx={{ alignItems: 'center' }}>
          <DialogContentText>{body}</DialogContentText>
          {qr && <Box component="img" src={qr} alt="QR" sx={{ width: 220, height: 220, bgcolor: '#fff', p: 1, borderRadius: 1 }} />}
          {code && <Typography variant="h5" sx={{ fontFamily: 'monospace', letterSpacing: 2 }}>{code}</Typography>}
          <TextField fullWidth value={link} slotProps={{ htmlInput: { readOnly: true } }} onFocus={(e) => e.target.select()} />
        </Stack>
      </DialogContent>
      <DialogFooter>
        <Button onClick={async () => toast(t(await copyText(link) ? 'toast.copied' : 'errors.unexpected_error'))}>{t('common.copy')}</Button>
        <Button variant="contained" onClick={onClose}>{t('common.done')}</Button>
      </DialogFooter>
    </Dialog>
  )
}

const tabSx = { minHeight: 40, minWidth: 0, px: 0.25, mr: 3, textTransform: 'none', fontSize: 14, color: 'text.secondary', '&.Mui-selected': { color: 'text.primary', fontWeight: 500 } }

export function Admin() {
  const { t } = useTranslation()
  const me = useMe()
  const [params, setParams] = useSearchParams()
  if (!me.data?.profile.is_admin) return <Alert severity="info">{t('errors.admin_only')}</Alert>
  const tab = params.get('tab') === 'usage' ? 'usage' : 'server'
  return (
    <Stack spacing={2} sx={{ maxWidth: 960 }}>
      <PageHeader title={t('admin.title')} />
      <Tabs value={tab} onChange={(_, v: string) => setParams(v === 'usage' ? { tab: 'usage' } : {}, { replace: true })}
        sx={{ minHeight: 40, borderBottom: 1, borderColor: 'divider', '& .MuiTabs-indicator': { height: 2 } }}>
        <Tab value="server" label={t('admin.tabServer')} sx={tabSx} />
        <Tab value="usage" label={t('admin.tabUsage')} sx={tabSx} />
      </Tabs>
      {tab === 'usage' ? <AdminUsage /> : (
        <>
          <ServerSettings />
          <ServerAiApps />
          <Updates />
          <Jobs timezone={me.data.profile.timezone} />
          <Invites />
          <Users selfId={me.data.id} />
          <Backups timezone={me.data.profile.timezone} />
          <Restore />
        </>
      )}
    </Stack>
  )
}

function ServerSettings() {
  const { t } = useTranslation()
  const errorText = useErrorText()
  const qc = useQueryClient()
  const instance = useInstance()
  const [name, setName] = useState<string | null>(null)
  const [signup, setSignup] = useState<'invite' | 'open' | null>(null)
  const [state, setState] = useState<{ error?: unknown; saved?: boolean; busy?: boolean }>({})
  if (!instance.data) return null

  async function save(e: FormEvent) {
    e.preventDefault()
    setState({ busy: true })
    try {
      await send('PATCH', '/v1/admin/instance', { name: name ?? undefined, signup: signup ?? undefined })
      await qc.invalidateQueries({ queryKey: ['instance'] })
      setState({ saved: true })
    } catch (err) {
      setState({ error: err })
    }
  }

  return (
    <FormSection title={t('admin.server')}>
      <Stack component="form" spacing={2} onSubmit={save}>
        <TextField label={t('setup.serverName')} required value={name ?? instance.data.name} onChange={(e) => setName(e.target.value)}
          helperText={t('setup.serverNameHint')} slotProps={{ htmlInput: { maxLength: 60 } }} />
        <TextField select label={t('admin.signup')} value={signup ?? instance.data.signup}
          onChange={(e) => setSignup(e.target.value as 'invite' | 'open')} helperText={t('admin.signupHint')}>
          <MenuItem value="invite">{t('admin.signupInvite')}</MenuItem>
          <MenuItem value="open">{t('admin.signupOpen')}</MenuItem>
        </TextField>
        {state.error ? <Alert severity="error">{errorText(state.error)}</Alert> : null}
        {state.saved ? <Alert severity="success">{t('profile.saved')}</Alert> : null}
        <Button type="submit" variant="outlined" loading={state.busy} sx={{ alignSelf: 'start' }}>{t('profile.save')}</Button>
      </Stack>
    </FormSection>
  )
}

const hhmm = (minute: number) => `${String(Math.floor(minute / 60)).padStart(2, '0')}:${String(minute % 60).padStart(2, '0')}`
const HALF_HOURS = Array.from({ length: 48 }, (_, i) => i * 30)

// Each job's time of day is shown and set in the admin's own timezone.
function Jobs({ timezone }: { timezone: string }) {
  const { t } = useTranslation()
  const errorText = useErrorText()
  const qc = useQueryClient()
  const jobs = useQuery({ queryKey: ['admin', 'jobs'], queryFn: () => api<Job[]>('/v1/admin/jobs'),
    refetchInterval: (q) => (q.state.data?.some((j) => asked(j) || j.running) ? 5000 : 60_000) })
  const [edits, setEdits] = useState<Partial<Record<JobName, { minute?: number; enabled?: boolean }>>>({})
  const [state, setState] = useState<{ error?: unknown; saved?: boolean; busy?: boolean }>({})
  if (jobs.isError) return <FormSection title={t('admin.jobs')}><Alert severity="error">{errorText(jobs.error)}</Alert></FormSection>
  if (!jobs.data) return null

  const lang = currentLanguage() === 'vi' ? 'vi-VN' : 'en-GB'
  const at = new Intl.DateTimeFormat(lang, { dateStyle: 'medium', timeStyle: 'short', timeZone: timezone })
  // The job's time of day here: when its next run falls, in the admin's timezone.
  const minuteOf = (job: Job) => {
    const parts = new Intl.DateTimeFormat('en-GB', { timeZone: timezone, hour: '2-digit', minute: '2-digit', hourCycle: 'h23' })
      .formatToParts(new Date(job.next_run_at))
    const part = (type: string) => Number(parts.find((p) => p.type === type)?.value ?? 0)
    return part('hour') * 60 + part('minute')
  }
  const edit = (name: JobName, change: { minute?: number; enabled?: boolean }) => {
    setState({})
    setEdits((e) => ({ ...e, [name]: { ...e[name], ...change } }))
  }
  const lastRun = (job: Job) => {
    if (asked(job)) return <Typography variant="body2">{t(`admin.jobStarting_${job.runs_within}`)}</Typography>
    if (!job.last_started_at) return <Typography variant="body2" color="textSecondary">{t('admin.jobNever')}</Typography>
    if (job.running) {
      return <Typography variant="body2">{t('admin.jobRunning', { when: at.format(new Date(job.last_started_at)) })}</Typography>
    }
    if (!job.last_finished_at || Date.parse(job.last_finished_at) < Date.parse(job.last_started_at)) {
      return <Typography variant="body2" color="error">{t('admin.jobUnfinished', { when: at.format(new Date(job.last_started_at)) })}</Typography>
    }
    const failed = job.last_result === 'failed'
    return (
      <>
        <Typography variant="body2" color={failed ? 'error' : 'success'}>
          {t(failed ? 'admin.jobFailed' : 'admin.jobDone', { when: at.format(new Date(job.last_finished_at)) })}
        </Typography>
        {job.last_detail && <Typography variant="caption" color="textSecondary" sx={{ wordBreak: 'break-word' }}>{job.last_detail}</Typography>}
      </>
    )
  }

  async function runNow(name: JobName) {
    setState({})
    try {
      await send('POST', `/v1/admin/jobs/${name}/run`)
    } catch (err) {
      setState({ error: err })
    } finally {
      await qc.invalidateQueries({ queryKey: ['admin', 'jobs'] })
    }
  }
  const off = (name: JobName) => !(edits[name]?.enabled ?? jobs.data?.find((j) => j.name === name)?.enabled ?? true)

  async function save() {
    setState({ busy: true })
    try {
      for (const [name, change] of Object.entries(edits) as [JobName, { minute?: number; enabled?: boolean }][]) {
        await send('PATCH', `/v1/admin/jobs/${name}`, {
          ...(change.minute !== undefined && { at_minute: change.minute, timezone }),
          ...(change.enabled !== undefined && { enabled: change.enabled }),
        })
      }
      setEdits({})
      setState({ saved: true })
    } catch (err) {
      setState({ error: err })
    } finally {
      await qc.invalidateQueries({ queryKey: ['admin', 'jobs'] })
    }
  }

  return (
    <FormSection title={t('admin.jobs')}>
      <Typography variant="body2" color="textSecondary">{t('admin.jobsHint', { timezone })}</Typography>
      <Box sx={{ overflowX: 'auto' }}>{/* phones: the table scrolls, not the page */}
        <Table size="small">
          <TableHead>
            <TableRow>
              <TableCell>{t('admin.job')}</TableCell>
              <TableCell>{t('admin.jobTime')}</TableCell>
              <TableCell>{t('admin.jobLast')}</TableCell>
            </TableRow>
          </TableHead>
          <TableBody>
            {jobs.data.map((job) => {
              const minute = edits[job.name]?.minute ?? minuteOf(job)
              const enabled = edits[job.name]?.enabled ?? job.enabled
              const choices = HALF_HOURS.includes(minute) ? HALF_HOURS : [...HALF_HOURS, minute].sort((a, b) => a - b)
              return (
                <TableRow key={job.name}>
                  <TableCell>
                    {t(`admin.jobNames.${job.name}`)}
                    <Box>
                      <Switch size="small" checked={enabled} onChange={(e) => edit(job.name, { enabled: e.target.checked })}
                        slotProps={{ input: { 'aria-label': t('admin.jobDaily', { job: t(`admin.jobNames.${job.name}`) }) } }} />
                      <Typography component="span" variant="body2" color="textSecondary">
                        {enabled ? t('admin.jobOn') : t(job.name === 'rates' ? 'admin.jobOff' : job.name === 'recurring' ? 'admin.jobOffRecurring' : 'admin.jobOffPlain')}
                      </Typography>
                    </Box>
                  </TableCell>
                  <TableCell>
                    <TextField select size="small" value={minute} onChange={(e) => edit(job.name, { minute: Number(e.target.value) })}
                      slotProps={{ htmlInput: { 'aria-label': t('admin.jobTimeOf', { job: t(`admin.jobNames.${job.name}`) }) } }}
                      sx={{ minWidth: 100 }}>
                      {choices.map((m) => <MenuItem key={m} value={m}>{hhmm(m)}</MenuItem>)}
                    </TextField>
                  </TableCell>
                  <TableCell>
                    {lastRun(job)}
                    {!asked(job) && !job.running && (
                      <Box><Button size="small" onClick={() => runNow(job.name)} sx={{ mt: 0.5, ml: -1 }}>{t('admin.runNow')}</Button></Box>
                    )}
                  </TableCell>
                </TableRow>
              )
            })}
          </TableBody>
        </Table>
      </Box>
      {off('backup') && <Alert severity="warning">{t('admin.backupOff')}</Alert>}
      {off('purge') && <Alert severity="warning">{t('admin.purgeOff')}</Alert>}
      {state.error ? <Alert severity="error">{errorText(state.error)}</Alert> : null}
      {state.saved ? <Alert severity="success">{t('profile.saved')}</Alert> : null}
      <Button variant="outlined" loading={state.busy} disabled={Object.keys(edits).length === 0} onClick={save} sx={{ alignSelf: 'start' }}>
        {t('profile.save')}
      </Button>
    </FormSection>
  )
}

// The running and newest version, and a one-click Update when the operator
// turned on the updater helper; otherwise the two commands to run on the server.
// While it runs, UpdatingNotice (on every page) takes over.
function Updates() {
  const { t } = useTranslation()
  const errorText = useErrorText()
  const update = useUpdating()
  const running = update?.phase === 'running'
  const [confirm, setConfirm] = useState(false)
  const [error, setError] = useState<unknown>(null)
  const info = useQuery({ queryKey: ['admin', 'update'], queryFn: () => api<UpdateInfo>('/v1/admin/update') })
  const d = info.data

  async function start() {
    setConfirm(false)
    setError(null)
    try {
      await send('POST', '/v1/admin/update')
      updating.start(d?.latest_version ?? null)
    } catch (err) {
      setError(err)
    }
  }

  if (!d) return null
  const notes = d.changelog_url ?? d.release_url
  return (
    <FormSection title={t('admin.updates')}>
      <Typography>
        {t('admin.version', { version: d.current_version })}
        {d.latest_version && ' · ' + t('admin.latest', { version: d.latest_version })}
      </Typography>
      {!update && d.status?.startsWith('done') ? <Alert severity="success">{t('admin.updateDone')}</Alert> : null}
      {!update && d.status?.startsWith('failed') ? <Alert severity="error">{t('admin.updateFailed', { detail: d.status })}</Alert> : null}
      {d.update_available && notes && (
        <Button href={notes} target="_blank" rel="noopener" sx={{ alignSelf: 'start' }}>{t('admin.releaseNotes')}</Button>
      )}
      {d.updater ? (
        <Button variant="outlined" loading={running} disabled={!d.update_available || !!update}
          onClick={() => setConfirm(true)} sx={{ alignSelf: 'start' }}>{t('admin.updateNow')}</Button>
      ) : d.update_available && (
        <>
          <Typography color="textSecondary">{t('admin.updateByHand')}</Typography>
          <Box component="pre" sx={{ m: 0, p: 1.5, bgcolor: 'action.hover', borderRadius: 1, overflowX: 'auto' }}>
            git pull{'\n'}docker compose up -d --build
          </Box>
          <Typography variant="body2" color="textSecondary">{t('admin.updaterHint')}</Typography>
        </>
      )}
      {error ? <Alert severity="error">{errorText(error)}</Alert> : null}
      <Dialog open={confirm} onClose={() => setConfirm(false)} fullWidth maxWidth="xs">
        <DialogTitle>{t('admin.updateNow')}</DialogTitle>
        <DialogContent><DialogContentText>{t('admin.updateConfirm', { version: d.latest_version })}</DialogContentText></DialogContent>
        <DialogFooter>
          <Button onClick={() => setConfirm(false)}>{t('common.cancel')}</Button>
          <Button variant="contained" onClick={start}>{t('admin.updateNow')}</Button>
        </DialogFooter>
      </Dialog>
    </FormSection>
  )
}

function Invites() {
  const { t } = useTranslation()
  const errorText = useErrorText()
  const qc = useQueryClient()
  const invites = useQuery({ queryKey: ['admin', 'invites'], queryFn: () => api<Invite[]>('/v1/admin/invites') })
  const [note, setNote] = useState('')
  const [days, setDays] = useState(7)
  const [created, setCreated] = useState<CreatedInvite | null>(null)
  const [now] = useState(() => Date.now())
  const [error, setError] = useState<unknown>(null)
  const [busy, setBusy] = useState(false)

  async function create(e: FormEvent) {
    e.preventDefault()
    setBusy(true)
    setError(null)
    try {
      setCreated(await send<CreatedInvite>('POST', '/v1/admin/invites', { note: note.trim() || null, days, server: window.location.origin }))
      setNote('')
      await qc.invalidateQueries({ queryKey: ['admin', 'invites'] })
    } catch (err) {
      setError(err)
    } finally {
      setBusy(false)
    }
  }

  async function revoke(id: string) {
    try {
      await send('DELETE', `/v1/admin/invites/${id}`)
      await qc.invalidateQueries({ queryKey: ['admin', 'invites'] })
    } catch (err) {
      setError(err)
    }
  }

  const status = (i: Invite) =>
    i.used_at ? t('admin.inviteUsed', { name: i.used_by_username ?? '' })
      : i.revoked_at ? t('admin.inviteRevoked')
        : Date.parse(i.expires_at) < now ? t('admin.inviteExpired')
          : t('admin.inviteOpen', { date: when(i.expires_at) })

  return (
    <FormSection title={t('admin.invites')}>
      <Typography color="textSecondary">{t('admin.invitesHint')}</Typography>
      <Stack component="form" direction={{ xs: 'column', sm: 'row' }} spacing={1} onSubmit={create}>
        <TextField size="small" label={t('admin.inviteNote')} value={note} onChange={(e) => setNote(e.target.value)}
          slotProps={{ htmlInput: { maxLength: 100 } }} fullWidth />
        <TextField size="small" select label={t('admin.inviteDays')} value={days} onChange={(e) => setDays(Number(e.target.value))}
          sx={{ width: { sm: 160 }, flexShrink: 0 }}>
          {[1, 7, 30].map((d) => <MenuItem key={d} value={d}>{t('admin.days', { count: d })}</MenuItem>)}
        </TextField>
        <Button type="submit" variant="outlined" loading={busy} sx={{ flexShrink: 0, whiteSpace: 'nowrap' }}>{t('admin.createInvite')}</Button>
      </Stack>
      {error ? <Alert severity="error">{errorText(error)}</Alert> : null}
      {invites.data && invites.data.length > 0 && (
        <Box sx={{ overflowX: 'auto' }}>{/* phones: the table scrolls, not the page */}
          <Table size="small">
            <TableHead>
              <TableRow>
                <TableCell>{t('admin.inviteNote')}</TableCell>
                <TableCell>{t('admin.created')}</TableCell>
                <TableCell>{t('admin.status')}</TableCell>
                <TableCell />
              </TableRow>
            </TableHead>
            <TableBody>
              {invites.data.map((i) => (
                <TableRow key={i.id}>
                  <TableCell>{i.note}</TableCell>
                  <TableCell>{when(i.created_at)}</TableCell>
                  <TableCell>{status(i)}</TableCell>
                  <TableCell align="right">
                    {!i.used_at && !i.revoked_at && Date.parse(i.expires_at) > now && (
                      <Button size="small" color="error" onClick={() => revoke(i.id)}>{t('admin.revoke')}</Button>
                    )}
                  </TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        </Box>
      )}
      {created && (
        <ShowOnce title={t('admin.inviteReady')} body={t('admin.inviteReadyBody', { date: when(created.expires_at) })}
          link={created.link ?? created.code} qr={created.qr} code={created.code} onClose={() => setCreated(null)} />
      )}
    </FormSection>
  )
}

function Users({ selfId }: { selfId: string }) {
  const { t } = useTranslation()
  const errorText = useErrorText()
  const qc = useQueryClient()
  const users = useQuery({ queryKey: ['admin', 'users'], queryFn: () => api<AdminUser[]>('/v1/admin/users') })
  const [reset, setReset] = useState<{ username: string; link: string } | null>(null)
  const [error, setError] = useState<unknown>(null)

  async function act(fn: () => Promise<unknown>) {
    setError(null)
    try {
      await fn()
      await qc.invalidateQueries({ queryKey: ['admin', 'users'] })
    } catch (err) {
      setError(err)
    }
  }

  return (
    <FormSection title={t('admin.users')}>
      {error ? <Alert severity="error">{errorText(error)}</Alert> : null}
      <Box sx={{ overflowX: 'auto' }}>{/* phones: the table scrolls, not the page */}
        <Table size="small">
          <TableHead>
            <TableRow>
              <TableCell>{t('auth.username')}</TableCell>
              <TableCell>{t('admin.lastSeen')}</TableCell>
              <TableCell>{t('admin.status')}</TableCell>
              <TableCell />
            </TableRow>
          </TableHead>
          <TableBody>
            {users.data?.map((u) => (
              <TableRow key={u.id}>
                <TableCell>
                  {u.username}{u.display_name ? ` (${u.display_name})` : ''}
                  {u.is_admin && <Chip size="small" label={t('admin.admin')} sx={{ ml: 1 }} />}
                </TableCell>
                <TableCell>{when(u.last_seen_at)}</TableCell>
                <TableCell>
                  {u.disabled_at ? t('admin.disabled') : u.deletion_requested_at ? t('admin.closing') : t('admin.active')}
                  {u.two_factor && ` · ${t('admin.twoFactor')}`}
                </TableCell>
                <TableCell align="right" sx={{ whiteSpace: 'nowrap' }}>
                  <Button size="small" onClick={() => act(async () => {
                    const r = await send<{ token: string }>('POST', `/v1/admin/users/${u.id}/reset`)
                    setReset({ username: u.username, link: `${window.location.origin}/reset?token=${r.token}` })
                  })}>{t('admin.resetLink')}</Button>
                  {u.id !== selfId && (
                    <Button size="small" color={u.disabled_at ? 'primary' : 'error'}
                      onClick={() => act(() => send('POST', `/v1/admin/users/${u.id}/disable`, { disabled: !u.disabled_at }))}>
                      {t(u.disabled_at ? 'admin.enable' : 'admin.disable')}
                    </Button>
                  )}
                </TableCell>
              </TableRow>
            ))}
          </TableBody>
        </Table>
      </Box>
      {reset && (
        <ShowOnce title={t('admin.resetReady', { name: reset.username })} body={t('admin.resetReadyBody')}
          link={reset.link} onClose={() => setReset(null)} />
      )}
    </FormSection>
  )
}

type BackupFile = { name: string; size: number; taken_at: string }

// The backups folder: each one downloads as one file that restores on its own, after the password (and code) again.
function Backups({ timezone }: { timezone: string }) {
  const { t } = useTranslation()
  const errorText = useErrorText()
  const lang = currentLanguage() === 'vi' ? 'vi-VN' : 'en-GB'
  const backups = useQuery({ queryKey: ['admin', 'backups'], queryFn: () => api<BackupFile[]>('/v1/admin/backups') })
  const twoFactor = useQuery({ queryKey: keys.twoFactor, queryFn: () => api<{ enabled: boolean }>('/v1/auth/two-factor') })
  const [asking, setAsking] = useState<BackupFile | null>(null)
  const [password, setPassword] = useState('')
  const [code, setCode] = useState('')
  const [state, setState] = useState<{ busy?: boolean; error?: unknown }>({})
  const needsCode = !!twoFactor.data?.enabled
  const at = new Intl.DateTimeFormat(lang, { dateStyle: 'medium', timeStyle: 'short', timeZone: timezone })
  const size = new Intl.NumberFormat(lang, { style: 'unit', unit: 'megabyte', maximumFractionDigits: 1 })
  const close = () => { setAsking(null); setPassword(''); setCode(''); setState({}) }

  async function get(e: FormEvent) {
    e.preventDefault()
    if (!asking) return
    setState({ busy: true })
    try {
      await download(`/v1/admin/backups/${encodeURIComponent(asking.name)}/download`,
        { password, ...(needsCode && { code: code.trim() }) })
      close()
    } catch (err) {
      setState({ error: err })
    }
  }

  return (
    <FormSection title={t('backups.title')}>
      <Typography color="textSecondary">{t('backups.intro')}</Typography>
      {backups.isError && <Alert severity="error">{errorText(backups.error)}</Alert>}
      {backups.data?.length === 0 && <Typography color="textSecondary">{t('backups.none')}</Typography>}
      {!!backups.data?.length && (
        <Box sx={{ overflowX: 'auto' }}>
          <Table size="small">
            <TableHead>
              <TableRow>
                <TableCell>{t('backups.taken')}</TableCell>
                <TableCell>{t('backups.size')}</TableCell>
                <TableCell />
              </TableRow>
            </TableHead>
            <TableBody>
              {backups.data.map((b) => (
                <TableRow key={b.name}>
                  <TableCell>{at.format(new Date(b.taken_at))}</TableCell>
                  <TableCell>{size.format(b.size / 2 ** 20)}</TableCell>
                  <TableCell align="right"><Button size="small" onClick={() => setAsking(b)}>{t('backups.download')}</Button></TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        </Box>
      )}
      <Dialog open={!!asking} onClose={close} fullWidth maxWidth="xs">
        <form onSubmit={get}>
          <DialogTitle>{t('backups.askTitle')}</DialogTitle>
          <DialogContent>
            <Stack spacing={2} sx={{ pt: 1 }}>
              <Typography variant="body2" color="textSecondary">{t('backups.askHint')}</Typography>
              <TextField type="password" label={t('restore.password')} required autoFocus value={password}
                onChange={(e) => setPassword(e.target.value)} autoComplete="current-password" />
              {needsCode && (
                <TextField label={t('restore.code')} required value={code} onChange={(e) => setCode(e.target.value)}
                  slotProps={{ htmlInput: { inputMode: 'numeric', autoComplete: 'one-time-code' } }} />
              )}
              {state.error ? <Alert severity="error">{errorText(state.error)}</Alert> : null}
            </Stack>
          </DialogContent>
          <DialogFooter>
            <Button onClick={close}>{t('common.cancel')}</Button>
            <Button type="submit" variant="contained" loading={state.busy} disabled={!password || (needsCode && code.trim().length < 6)}>
              {t('backups.download')}
            </Button>
          </DialogFooter>
        </form>
      </Dialog>
    </FormSection>
  )
}

// Replaces everything on this server with a backup: the API checks the file and stops the server, which restores it
// as it starts again. The restored database has the sessions of the backup's day, so this browser signs in again.
function Restore() {
  const { t } = useTranslation()
  const errorText = useErrorText()
  const lang = currentLanguage()
  const last = useQuery({ queryKey: ['admin', 'restore'], queryFn: () => api<RestoreStatus | null>('/v1/admin/restore') })
  const twoFactor = useQuery({ queryKey: keys.twoFactor, queryFn: () => api<{ enabled: boolean }>('/v1/auth/two-factor') })
  const [file, setFile] = useState<File | null>(null)
  const [password, setPassword] = useState('')
  const [code, setCode] = useState('')
  const [sure, setSure] = useState(false)
  const [state, setState] = useState<{ busy?: boolean; error?: unknown; restarting?: boolean }>({})
  const needsCode = !!twoFactor.data?.enabled
  const ready = !!file && !!password && sure && (!needsCode || code.trim().length >= 6)
  const when = (iso: string) => new Intl.DateTimeFormat(lang === 'vi' ? 'vi-VN' : 'en-GB', { dateStyle: 'medium', timeStyle: 'short' })
    .format(new Date(iso))

  async function start(e: FormEvent) {
    e.preventDefault()
    if (!ready || !file) return
    const form = new FormData()
    form.append('file', file)
    form.append('password', password)
    form.append('confirm', 'true')
    if (needsCode) form.append('code', code.trim())
    setState({ busy: true })
    try {
      await upload('/v1/admin/restore', form)
    } catch (err) {
      setState({ error: err })
      return
    }
    setState({ restarting: true })
    await waitForServer()
    session.set(null)
  }

  return (
    <FormSection title={t('restore.title')}>
      <Typography color="textSecondary">{t('restore.intro')}</Typography>
      {last.data && (
        <Typography variant="body2">
          {t('restore.last', { status: t(`restore.statuses.${last.data.status}`), date: when(last.data.at) })}
          {last.data.detail && <> · {last.data.detail}</>}
        </Typography>
      )}
      {state.restarting ? (
        <Alert severity="info">{t('restore.restarting')}</Alert>
      ) : (
        <Stack component="form" spacing={2} onSubmit={start}>
          <FileField label={t('restore.file')} button={t('restore.choose')} file={file} onChange={setFile} accept=".tar,.dump" />
          <Stack direction={{ xs: 'column', sm: 'row' }} spacing={2}>
            <TextField type="password" label={t('restore.password')} required value={password} onChange={(e) => setPassword(e.target.value)}
              autoComplete="current-password" sx={{ flex: 1 }} />
            {needsCode && (
              <TextField label={t('restore.code')} required value={code} onChange={(e) => setCode(e.target.value)}
                slotProps={{ htmlInput: { inputMode: 'numeric', autoComplete: 'one-time-code' } }} sx={{ flex: 1 }} />
            )}
          </Stack>
          <FormControlLabel control={<Checkbox checked={sure} onChange={(e) => setSure(e.target.checked)} />} label={t('restore.confirm')} />
          {state.error ? <Alert severity="error">{errorText(state.error)}</Alert> : null}
          <Button type="submit" variant="contained" color="error" loading={state.busy} disabled={!ready} sx={{ alignSelf: 'start' }}>
            {t('restore.submit')}
          </Button>
        </Stack>
      )}
    </FormSection>
  )
}
