import Alert from '@mui/material/Alert'
import Button from '@mui/material/Button'
import Dialog from '@mui/material/Dialog'
import DialogContent from '@mui/material/DialogContent'
import DialogContentText from '@mui/material/DialogContentText'
import DialogTitle from '@mui/material/DialogTitle'
import FormControlLabel from '@mui/material/FormControlLabel'
import Link from '@mui/material/Link'
import Stack from '@mui/material/Stack'
import Switch from '@mui/material/Switch'
import TextField from '@mui/material/TextField'
import Typography from '@mui/material/Typography'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { useRef, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { currentLanguage } from '../i18n'
import { api, send, type Book } from '../lib/api'
import { copyText } from '../lib/clipboard'
import { useToast } from '../lib/toast'
import { DialogFooter } from './DialogFooter'
import { useErrorText } from './errors'
import { FormSection } from './Page'
import { quiet } from './quiet'

type Feed = { show_amounts: boolean; created_at: string; last_read_at: string | null }
type MadeFeed = Feed & { token: string; path: string }

export function CalendarLink({ book }: { book: Book }) {
  const { t } = useTranslation()
  const errorText = useErrorText()
  const toast = useToast()
  const qc = useQueryClient()
  const key = ['books', book.id, 'calendar-feed']
  const feed = useQuery({ queryKey: key, queryFn: () => api<Feed | null>(`/v1/books/${book.id}/calendar-feed`) })
  const [path, setPath] = useState<string | null>(null)
  const [asking, setAsking] = useState<'replace' | 'off' | null>(null)
  const [busy, setBusy] = useState(false)
  const running = useRef(false)
  const [error, setError] = useState<unknown>(null)
  const url = `/v1/books/${book.id}/calendar-feed`
  const locale = currentLanguage() === 'vi' ? 'vi-VN' : 'en-GB'
  const when = new Intl.DateTimeFormat(locale, { dateStyle: 'medium', timeStyle: 'short' })

  async function run(action: () => Promise<void>) {
    if (running.current) return
    running.current = true
    setBusy(true)
    setError(null)
    try {
      await action()
    } catch (err) {
      setError(err)
    } finally {
      running.current = false
      setBusy(false)
      setAsking(null)
      await qc.invalidateQueries({ queryKey: key })
    }
  }

  const make = () => run(async () => {
    const body = asking === 'replace' && feed.data ? { show_amounts: feed.data.show_amounts } : {}
    const made = await send<MadeFeed>('POST', url, body)
    setPath(made.path)
  })
  const turnOff = () => run(async () => {
    await send('DELETE', url)
    setPath(null)
  })
  const setAmounts = (show_amounts: boolean) => run(async () => {
    await send('PATCH', url, { show_amounts })
  })

  const data = feed.data
  const full = path ? window.location.origin + path : null

  return (
    <FormSection title={t('calendar.title')}>
      {full ? <Typography variant="body2">{t('calendar.once')}</Typography> : data ? (
        <Stack spacing={1}>
          <Typography variant="body2">
            {data.last_read_at
              ? t('calendar.on', { when: when.format(new Date(data.created_at)), read: when.format(new Date(data.last_read_at)) })
              : t('calendar.onUnread', { when: when.format(new Date(data.created_at)) })}
          </Typography>
          <Typography variant="caption" color="textSecondary">{t('calendar.lost')}</Typography>
        </Stack>
      ) : <Typography variant="body2" color="textSecondary">{t('calendar.intro')}</Typography>}
      {error ? <Alert severity="error">{errorText(error)}</Alert> : null}
      {feed.isError ? <Alert severity="error">{errorText(feed.error)}</Alert> : null}
      {data === null && (
        <Button variant="outlined" loading={busy} onClick={make} sx={{ alignSelf: 'start' }}>{t('calendar.turnOn')}</Button>
      )}
      {full && (
        <Stack spacing={1.5}>
          <TextField label={t('calendar.link')} value={full} size="small" fullWidth slotProps={{ input: { readOnly: true } }}
            onFocus={(e) => e.target.select()} />
          <Stack direction="row" spacing={2} sx={{ alignItems: 'center' }}>
            <Button variant="outlined" onClick={async () => toast(t(await copyText(full) ? 'toast.copied' : 'errors.unexpected_error'))}>
              {t('common.copy')}
            </Button>
            <Link href={`webcal://${window.location.host}${path}`} variant="body2">{t('calendar.open')}</Link>
          </Stack>
          <Typography variant="body2" color="textSecondary">{t('calendar.help')}</Typography>
          <Alert severity="warning">{t('calendar.warning')}</Alert>
        </Stack>
      )}
      {data && (
        <>
          <Stack>
            <FormControlLabel
              control={<Switch checked={data.show_amounts} disabled={busy} onChange={(e) => setAmounts(e.target.checked)} />}
              label={t('calendar.showAmounts')}
            />
            <Typography variant="caption" color="textSecondary">{t(data.show_amounts ? 'calendar.amountsOn' : 'calendar.amountsOff')}</Typography>
          </Stack>
          <Stack direction="row" spacing={2} sx={{ borderTop: 1, borderColor: 'divider', pt: 2 }}>
            <Button disabled={busy} sx={{ ...quiet, color: 'primary.main' }} onClick={() => setAsking('replace')}>{t('calendar.replace')}</Button>
            <Button color="error" disabled={busy} sx={quiet} onClick={() => setAsking('off')}>{t('calendar.turnOff')}</Button>
          </Stack>
        </>
      )}
      <Dialog open={asking !== null} onClose={() => setAsking(null)} fullWidth maxWidth="xs">
        <DialogTitle>{asking === 'off' ? t('calendar.offTitle') : t('calendar.replaceTitle')}</DialogTitle>
        <DialogContent>
          <DialogContentText>{asking === 'off' ? t('calendar.offBody') : t('calendar.replaceBody')}</DialogContentText>
        </DialogContent>
        <DialogFooter>
          <Button onClick={() => setAsking(null)}>{t('common.cancel')}</Button>
          {asking === 'off' ? (
            <Button color="error" variant="contained" loading={busy} onClick={turnOff}>{t('calendar.turnOff')}</Button>
          ) : (
            <Button variant="contained" loading={busy} onClick={make}>{t('calendar.replace')}</Button>
          )}
        </DialogFooter>
      </Dialog>
    </FormSection>
  )
}
