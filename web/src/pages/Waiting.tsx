import ChevronLeftIcon from '@mui/icons-material/ChevronLeft'
import Alert from '@mui/material/Alert'
import Box from '@mui/material/Box'
import Button from '@mui/material/Button'
import CircularProgress from '@mui/material/CircularProgress'
import Link from '@mui/material/Link'
import Stack from '@mui/material/Stack'
import Typography from '@mui/material/Typography'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import type { TFunction } from 'i18next'
import { useState } from 'react'
import { useTranslation } from 'react-i18next'
import { Link as RouterLink, useNavigate, useParams } from 'react-router'
import { useErrorText } from '../components/errors'
import { currentLanguage } from '../i18n'
import { api, ApiError, send, type McpChange } from '../lib/api'
import { FIELDS, readChange, useDraftValue, newCategory } from '../lib/draftFields'
import { mcpKey } from '../lib/mcp'

const PAGES = { transaction: 'transactions', account: 'accounts', contact: 'people', category: 'categories' }
const card = { border: 1, borderColor: 'divider', borderRadius: 2, p: 2 }

// What connected AI apps prepared, for the user to save or discard. /waiting/:changeId is the link an app gives out.
export function Waiting({ bookId }: { bookId: string }) {
  const { t } = useTranslation()
  const errorText = useErrorText()
  const navigate = useNavigate()
  const { changeId } = useParams()
  const changes = useQuery({ queryKey: [...mcpKey, 'changes'], queryFn: () => api<McpChange[]>('/v1/me/mcp/changes') })
  // Saved while this page is open: they stay, to say so.
  const [savedHere, setSavedHere] = useState<string[]>([])
  const all = changes.data ?? []
  const shown = all.filter((c) => !c.saved_at || c.id === changeId || savedHere.includes(c.id))
    .sort((a, b) => Number(b.id === changeId) - Number(a.id === changeId))
  const missing = !!changeId && !!changes.data && !all.some((c) => c.id === changeId)

  return (
    <Stack spacing={2} sx={{ maxWidth: 720 }}>
      <Box>
        <Link component={RouterLink} to={`/books/${bookId}/settings/you/ai-apps`} variant="body2" color="textSecondary" underline="hover"
          sx={{ display: 'inline-flex', alignItems: 'center', minHeight: 36, ml: -0.5 }}>
          <ChevronLeftIcon fontSize="small" />{`${t('settings.title')} / ${t('settings.aiKeyApps')}`}
        </Link>
        <Typography variant="h1">{t('waiting.title')}</Typography>
      </Box>
      {changes.isPending && <CircularProgress />}
      {changes.isError && <Alert severity="error">{errorText(changes.error)}</Alert>}
      {missing ? (
        <Stack spacing={1} sx={card}>
          <Typography variant="h2">{t('waiting.notFound')}</Typography>
          <Typography variant="body2">{t('waiting.notFoundWhy')}</Typography>
          <Button variant="outlined" sx={{ alignSelf: 'start' }} onClick={() => navigate('/waiting')}>{t('waiting.seeAll')}</Button>
        </Stack>
      ) : changes.data && (
        <>
          <Typography variant="body2" color="textSecondary">{t(shown.length ? 'waiting.intro' : 'waiting.empty')}</Typography>
          {shown.map((c) => (
            <Change key={c.id} change={c} onSaved={() => setSavedHere((s) => [...s, c.id])}
              onDiscarded={() => { if (c.id === changeId) navigate('/waiting', { replace: true }) }} />
          ))}
          {shown.length > 0 && <Typography variant="caption" color="textSecondary">{t('waiting.kept')}</Typography>}
        </>
      )}
    </Stack>
  )
}

function formatWhen(iso: string, t: TFunction) {
  const locale = currentLanguage() === 'vi' ? 'vi-VN' : 'en-GB'
  const at = new Date(iso)
  const time = new Intl.DateTimeFormat(locale, { hour: '2-digit', minute: '2-digit' }).format(at)
  const day = new Date()
  if (at.toDateString() === day.toDateString()) return t('mcp.todayAt', { time })
  day.setDate(day.getDate() - 1)
  if (at.toDateString() === day.toDateString()) return t('waiting.yesterdayAt', { time })
  return `${new Intl.DateTimeFormat(locale, { day: 'numeric', month: 'short' }).format(at)}, ${time}`
}

function Change({ change, onSaved, onDiscarded }: { change: McpChange; onSaved: () => void; onDiscarded: () => void }) {
  const { t } = useTranslation()
  const errorText = useErrorText()
  const navigate = useNavigate()
  const qc = useQueryClient()
  const value = useDraftValue()
  const when = formatWhen(change.created_at, t)
  const [busy, setBusy] = useState<'save' | 'discard' | null>(null)
  const [error, setError] = useState<unknown>(null)

  const { now, was, record, person, category, title: titleKey } = readChange(change)
  const title = t(titleKey)
  const label = (f: string) => now.lending && f === 'account' ? t('waiting.from') : t(`assistant.field.${f}`)
  const written = (f: string, v?: string) => {
    const text = value(f, v)
    const theirs = now.lending === 'i_lent' || now.lending === 'i_repaid_them' ? 'to_account' : 'account'
    return person && f === theirs ? t('waiting.newPersonNamed', { name: text }) : text
  }
  const fields = FIELDS.filter((f) => now[f] || was?.[f])
  // 404: what it changes was deleted meanwhile.
  const stale = error instanceof ApiError && (error.message === 'conflict' || error.status === 404)
  const saved = !!change.saved_at

  async function act(kind: 'save' | 'discard') {
    setBusy(kind)
    setError(null)
    try {
      await send(kind === 'save' ? 'POST' : 'DELETE', `/v1/me/mcp/changes/${change.id}${kind === 'save' ? '/save' : ''}`)
      if (kind === 'save') onSaved()
      else onDiscarded()
      await qc.invalidateQueries()
    } catch (err) {
      setError(err)
      await qc.invalidateQueries({ queryKey: mcpKey })
    }
    setBusy(null)
  }

  return (
    <Stack component="section" spacing={1.5} aria-label={title} sx={card}>
      <Box>
        <Typography variant="h2">{title}</Typography>
        <Typography variant="caption" color="textSecondary">{`${change.book} · ${change.app}, ${when}`}</Typography>
      </Box>
      <Box sx={{ display: 'grid', gridTemplateColumns: 'max-content minmax(0, 1fr)', columnGap: 2, rowGap: 0.5, typography: 'body2', overflowWrap: 'anywhere' }}>
        {fields.map((f) => (
          <Box key={f} sx={{ display: 'contents' }}>
            <Box component="span" sx={{ color: 'text.secondary' }}>{label(f)}</Box>
            <span>{was && (was[f] ?? '') !== (now[f] ?? '') ? `${written(f, was[f])} → ${written(f, now[f])}` : written(f, now[f])}</span>
          </Box>
        ))}
      </Box>
      {category && <Typography variant="body2">{newCategory(t, category)}</Typography>}
      {saved && <Typography variant="body2" role="status">{t(was ? 'waiting.savedEdit' : 'waiting.savedNew')}</Typography>}
      {!saved && !change.can_save && <Typography variant="body2">{t('waiting.viewOnly')}</Typography>}
      {stale ? <Alert severity="warning">{t('waiting.stale')}</Alert> : error ? <Alert severity="error">{errorText(error)}</Alert> : null}
      <Stack direction="row" spacing={1}>
        {saved ? (
          <Button variant="outlined" onClick={() => navigate(`/books/${change.book_id}/${PAGES[record.type]}`)}>{t('waiting.open')}</Button>
        ) : (
          <>
            {change.can_save && !stale && (
              <Button variant="contained" loading={busy === 'save'} disabled={!!busy} onClick={() => act('save')}>{t('assistant.save')}</Button>
            )}
            <Button sx={{ color: 'text.secondary' }} loading={busy === 'discard'} disabled={!!busy} onClick={() => act('discard')}>
              {t('waiting.discard')}
            </Button>
          </>
        )}
      </Stack>
    </Stack>
  )
}
