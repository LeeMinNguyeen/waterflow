import Alert from '@mui/material/Alert'
import Box from '@mui/material/Box'
import Button from '@mui/material/Button'
import ButtonBase from '@mui/material/ButtonBase'
import Dialog from '@mui/material/Dialog'
import DialogContent from '@mui/material/DialogContent'
import DialogTitle from '@mui/material/DialogTitle'
import Stack from '@mui/material/Stack'
import TextField from '@mui/material/TextField'
import Typography from '@mui/material/Typography'
import { useQueryClient } from '@tanstack/react-query'
import { useState, type ReactNode } from 'react'
import { useTranslation } from 'react-i18next'
import { Link as RouterLink } from 'react-router'
import { DialogFooter } from '../components/DialogFooter'
import { useErrorText } from '../components/errors'
import { McpAbilities, McpChoices } from '../components/McpParts'
import { FormSection } from '../components/Page'
import { currentLanguage } from '../i18n'
import { ApiError, send, type Mcp, type McpConnection } from '../lib/api'
import { copyText } from '../lib/clipboard'
import { abilities, access, isPublicAddress, mcpKey, useMcp, type McpAccess } from '../lib/mcp'
import { useToast } from '../lib/toast'

export function AiApps() {
  const { t } = useTranslation()
  const errorText = useErrorText()
  const mcp = useMcp()
  return (
    <Stack spacing={2} sx={{ maxWidth: 720 }}>
      {!mcp.data?.connections.length && <Typography variant="body2" color="textSecondary">{t('mcp.intro')}</Typography>}
      {mcp.isError && <Alert severity="error">{errorText(mcp.error)}</Alert>}
      {mcp.data && !mcp.data.on && <Alert severity="info">{t('errors.mcp_off')}</Alert>}
      {mcp.data?.on && (
        <>
          {mcp.data.connections.length > 0 && <Connected mcp={mcp.data} />}
          {!isPublicAddress(mcp.data.address) ? <Unreachable guide={mcp.data.guide_url} />
            : mcp.data.connections.length > 0 ? <Another address={mcp.data.address} />
              : <Connect address={mcp.data.address} another={false} />}
        </>
      )}
    </Stack>
  )
}

function WaitingBanner({ count }: { count: number }) {
  const { t } = useTranslation()
  return (
    <ButtonBase component={RouterLink} to="/waiting" sx={{ display: 'block', textAlign: 'left', border: 1, borderColor: 'primary.main', borderRadius: 2, p: 2 }}>
      <Typography variant="body2" sx={{ fontWeight: 600 }}>{t('waiting.banner', { count })}</Typography>
      <Typography variant="body2" color="textSecondary">{t('waiting.bannerHint')}</Typography>
    </ButtonBase>
  )
}

function lastUsed(iso: string, today: string) {
  const at = new Date(iso)
  const locale = currentLanguage() === 'vi' ? 'vi-VN' : 'en-GB'
  return at.toDateString() === new Date().toDateString()
    ? today.replace('{{time}}', new Intl.DateTimeFormat(locale, { hour: '2-digit', minute: '2-digit' }).format(at))
    : new Intl.DateTimeFormat(locale, { day: 'numeric', month: 'short' }).format(at)
}

function Connected({ mcp }: { mcp: Mcp }) {
  const { t } = useTranslation()
  const errorText = useErrorText()
  const qc = useQueryClient()
  const [changing, setChanging] = useState<(McpAccess & { id: string; app: string; wrote: boolean }) | null>(null)
  const [state, setState] = useState<{ error?: unknown; busy?: boolean }>({})
  const names = new Map(mcp.books.map((b) => [b.id, b.name]))
  const list = new Intl.ListFormat(currentLanguage())
  // Only what's still allowed: a book turned off while the dialog is open is dropped.
  const ticked = changing ? access(mcp.books, changing) : { books: [], write: [] }
  const change = (c: McpConnection) => {
    setState({})
    setChanging({ id: c.id, app: c.app, books: c.books, wrote: c.write.length > 0, prepare: c.write.length > 0,
      not: c.write.length ? c.books.filter((id) => !c.write.includes(id)) : [] })
  }

  async function run(call: () => Promise<unknown>) {
    setState({ busy: true })
    try {
      await call()
      await qc.invalidateQueries({ queryKey: mcpKey })
      setChanging(null)
      setState({})
    } catch (error) {
      await qc.invalidateQueries({ queryKey: mcpKey })
      setState({ error })
    }
  }
  // Gone already (disconnected in another tab) is what was asked for.
  const disconnect = (id: string) => send('DELETE', `/v1/me/mcp/connections/${id}`).catch((e) => {
    if (!(e instanceof ApiError && e.status === 404)) throw e
  })
  const reads = (c: McpConnection) => {
    const [books, write] = [c.books, c.write].map((ids) => list.format(ids.flatMap((id) => names.get(id) ?? [])))
    return !books ? t('mcp.readsNone') : write ? t('mcp.preparesIn', { books, write }) : t('mcp.readsBooks', { books })
  }

  return (
    <FormSection title={t('mcp.title')}>
      {mcp.waiting > 0 && <WaitingBanner count={mcp.waiting} />}
      <Box>
        {mcp.connections.map((c) => (
          <Stack key={c.id} direction="row" sx={{ flexWrap: 'wrap', alignItems: 'center', justifyContent: 'space-between', gap: 2, py: 1.5,
            '& + &': { borderTop: 1, borderColor: 'divider' } }}>
            <Box sx={{ flex: '1 1 240px', minWidth: 0 }}>
              <Typography variant="body2">{c.app}</Typography>
              <Typography variant="body2" color="textSecondary" sx={{ fontSize: 13 }}>{reads(c)}</Typography>
              <Typography variant="caption" color="textSecondary">
                {t('mcp.signsIn', { host: c.sends_to, when: lastUsed(c.last_used_at, t('mcp.todayAt', { time: '{{time}}' })) })}
              </Typography>
            </Box>
            <Stack direction="row" spacing={1}>
              <Button sx={{ color: 'primary.main' }} onClick={() => change(c)}>{t('mcp.changeAccess')}</Button>
              <Button color="error" disabled={state.busy} onClick={() => run(() => disconnect(c.id))}>
                {t('mcp.disconnect')}
              </Button>
            </Stack>
          </Stack>
        ))}
      </Box>
      {state.error && !changing ? <Alert severity="error">{errorText(state.error)}</Alert> : null}
      <Typography variant="caption" color="textSecondary">{t('mcp.note')}</Typography>
      <Dialog open={!!changing} onClose={() => setChanging(null)} fullWidth maxWidth="xs">
        <DialogTitle>{t('mcp.changeAccess')}</DialogTitle>
        <DialogContent>
          {changing && (
            <Stack spacing={2}>
              <McpChoices books={mcp.books} value={changing} onChange={(a) => setChanging({ ...changing, ...a })} />
              <McpAbilities may={abilities(changing.prepare, ticked)} />
              {changing.wrote && <Typography variant="caption" color="textSecondary">{t('mcp.backToRead', { app: changing.app })}</Typography>}
              {state.error ? <Alert severity="error">{errorText(state.error)}</Alert> : null}
            </Stack>
          )}
        </DialogContent>
        <DialogFooter>
          <Button onClick={() => setChanging(null)}>{t('common.cancel')}</Button>
          <Button variant="contained" loading={state.busy} disabled={!ticked.books.length}
            onClick={() => changing && run(() => send('PUT', `/v1/me/mcp/connections/${changing.id}`, ticked))}>
            {t('profile.save')}
          </Button>
        </DialogFooter>
      </Dialog>
    </FormSection>
  )
}

function Another({ address }: { address: string }) {
  const { t } = useTranslation()
  const [open, setOpen] = useState(false)
  return open ? <Connect address={address} another />
    : <Button variant="outlined" sx={{ alignSelf: 'start' }} onClick={() => setOpen(true)}>{t('mcp.connectAnother')}</Button>
}

function Step({ n, children }: { n: number; children: ReactNode }) {
  return (
    <Stack direction="row" spacing={1.5}>
      <Typography variant="body2" color="textDisabled">{n}</Typography>
      <Stack spacing={1} sx={{ flex: 1, minWidth: 0 }}>{children}</Stack>
    </Stack>
  )
}

function Connect({ address, another }: { address: string; another: boolean }) {
  const { t } = useTranslation()
  const toast = useToast()
  return (
    <>
      <FormSection title={t(another ? 'mcp.connectAnother' : 'mcp.connect')}>
        <Step n={1}>
          <Typography variant="body2">{t('mcp.step1')}</Typography>
          <Stack direction="row" spacing={1} sx={{ maxWidth: 480 }}>
            <TextField size="small" fullWidth value={address} slotProps={{ htmlInput: { readOnly: true, 'aria-label': t('mcp.address') } }} />
            <Button variant="outlined" onClick={async () => toast(t(await copyText(address) ? 'mcp.copied' : 'mcp.copyFailed'))}>{t('mcp.copy')}</Button>
          </Stack>
        </Step>
        <Step n={2}><Typography variant="body2">{t('mcp.step2')}</Typography></Step>
        <Step n={3}><Typography variant="body2">{t('mcp.step3')}</Typography></Step>
        {another && <Typography variant="caption" color="textSecondary">{t('mcp.company')}</Typography>}
      </FormSection>
      {!another && (
        <FormSection title={t('mcp.can')}>
          <McpAbilities />
          <Typography variant="caption" color="textSecondary">{t('mcp.company')}</Typography>
        </FormSection>
      )}
    </>
  )
}

function Unreachable({ guide }: { guide: string | null }) {
  const { t } = useTranslation()
  return (
    <FormSection title={t('mcp.unreachableTitle')}>
      <Typography variant="body2">{t('mcp.unreachable')}</Typography>
      <Typography variant="body2" color="textSecondary">{t('mcp.unreachableAsk')}</Typography>
      {guide && <Button variant="outlined" href={guide} target="_blank" rel="noreferrer" sx={{ alignSelf: 'start' }}>{t('mcp.guide')}</Button>}
    </FormSection>
  )
}
