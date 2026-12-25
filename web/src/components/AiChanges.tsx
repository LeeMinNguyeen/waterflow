import Box from '@mui/material/Box'
import Button from '@mui/material/Button'
import Link from '@mui/material/Link'
import Stack from '@mui/material/Stack'
import Typography from '@mui/material/Typography'
import useMediaQuery from '@mui/material/useMediaQuery'
import { useTheme } from '@mui/material/styles'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { useCallback, useEffect, useRef, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { Link as RouterLink } from 'react-router'
import { currentLanguage } from '../i18n'
import { api, ApiError, send, type Book, type Dashboard, type McpChange } from '../lib/api'
import { FIELDS, readChange, useDraftValue, newCategory } from '../lib/draftFields'
import { shiftDay, todayIn } from '../lib/labels'
import { mcpKey, useMcp } from '../lib/mcp'
import { useErrorText } from './errors'
import { Money } from './Money'

export const UNDO_MS = 5000
type State = 'saving' | 'saved' | 'discarded' | 'discarding'
const PAGES = { transaction: 'transactions', account: 'accounts', contact: 'people', category: 'categories' }
const without = <T,>(o: Record<string, T>, id: string) => Object.fromEntries(Object.entries(o).filter(([k]) => k !== id))

// The Overview's list of what AI apps prepared for this book. A discard is sent only once it can't be undone any more,
// or on leaving the page.
export function AiChanges({ book, accounts }: { book: Book; accounts: Dashboard['accounts'] }) {
  const { t } = useTranslation()
  const qc = useQueryClient()
  const desktop = useMediaQuery(useTheme().breakpoints.up('md'))
  const on = !!useMcp().data?.on
  const changes = useQuery({ queryKey: [...mcpKey, 'changes'], queryFn: () => api<McpChange[]>('/v1/me/mcp/changes'), enabled: on })
  const [rows, setRows] = useState<Record<string, State>>({})
  const [errors, setErrors] = useState<Record<string, { error: unknown; discard?: boolean }>>({})
  const [savingAll, setSavingAll] = useState(false)
  const timers = useRef(new Map<string, number>())
  const later = useRef(new Map<string, number>())

  const drop = (id: string) => setRows((r) => without(r, id))
  // Out of the cache before the request, so the waiting page can't offer to save what is being discarded.
  const sendDiscard = useCallback((id: string) => {
    timers.current.delete(id)
    qc.setQueryData<McpChange[]>([...mcpKey, 'changes'], (list) => list?.filter((c) => c.id !== id))
    return api(`/v1/me/mcp/changes/${id}`, { method: 'DELETE', keepalive: true })
  }, [qc])
  async function discardNow(id: string) {
    setRows((r) => ({ ...r, [id]: 'discarding' }))
    try {
      await sendDiscard(id)
    } catch (err) {
      if (!(err instanceof ApiError && err.status === 404)) setErrors((e) => ({ ...e, [id]: { error: err, discard: true } }))
    }
    await qc.invalidateQueries({ queryKey: mcpKey })
    drop(id)
  }
  useEffect(() => {
    const waiting = timers.current
    const shown = later.current
    const flush = () => waiting.forEach((timer, id) => {
      window.clearTimeout(timer)
      drop(id)
      void sendDiscard(id).catch(() => {}).then(() => qc.invalidateQueries({ queryKey: mcpKey }))
    })
    window.addEventListener('pagehide', flush)        // a reload or a closed tab unmounts nothing
    return () => {
      window.removeEventListener('pagehide', flush)
      shown.forEach((timer) => window.clearTimeout(timer))
      flush()
    }
  }, [qc, sendDiscard])

  async function save(id: string) {
    setRows((r) => ({ ...r, [id]: 'saving' }))
    setErrors((e) => without(e, id))
    try {
      await send('POST', `/v1/me/mcp/changes/${id}/save`)
      await qc.invalidateQueries()
      setRows((r) => ({ ...r, [id]: 'saved' }))
      later.current.set(id, window.setTimeout(() => drop(id), UNDO_MS))
    } catch (err) {
      drop(id)
      setErrors((e) => ({ ...e, [id]: { error: err } }))
      await qc.invalidateQueries({ queryKey: mcpKey })
    }
  }
  function discard(id: string) {
    setRows((r) => ({ ...r, [id]: 'discarded' }))
    timers.current.set(id, window.setTimeout(() => void discardNow(id), UNDO_MS))
  }
  function undo(id: string) {
    window.clearTimeout(timers.current.get(id))
    timers.current.delete(id)
    drop(id)
  }

  const all = changes.data ?? []
  const here = all.filter((c) => c.book_id === book.id && (rows[c.id] ? rows[c.id] !== 'discarding' : !c.saved_at))
  if (!on || !here.length) return null
  const open = here.filter((c) => rows[c.id] !== 'saved' && rows[c.id] !== 'discarded')
  // A new account and an edit are read in full on their own page first.
  const direct = (c: McpChange) => {
    const { was, record } = readChange(c)
    return !was && record.type !== 'account'
  }
  const stale = (id: string) => {
    const e = errors[id]?.error
    return e instanceof ApiError && (e.message === 'conflict' || e.status === 404)
  }
  const fresh = open.filter((c) => direct(c) && c.can_save && !stale(c.id) && !rows[c.id] && !errors[c.id]?.discard)
  const failed = open.filter((c) => errors[c.id] && !errors[c.id].discard).length
  const elsewhere = all.filter((c) => c.book_id !== book.id && !c.saved_at)
  const otherBooks = [...new Set(elsewhere.map((c) => c.book))]

  async function saveAll() {
    setSavingAll(true)
    for (const c of fresh) await save(c.id)
    setSavingAll(false)
  }

  const saveNew = (fresh.length > 1 || savingAll) && (
    <Button variant="outlined" loading={savingAll} onClick={saveAll}>{t('dash.aiSaveNew', { count: fresh.length })}</Button>
  )

  return (
    <Box component="section" aria-label={t('dash.aiSection')} sx={{ borderBottom: 1, borderColor: 'divider', py: 3 }}>
      {open.length > 0 && (
        <Stack direction="row" sx={{ flexWrap: 'wrap', justifyContent: 'space-between', alignItems: 'center', gap: 1.5, mb: 1.5 }}>
          <Box>
            <Typography variant="h2">{t('dash.aiTitle', { count: open.length })}</Typography>
            <Typography variant="body2" color="textSecondary">
              {t('dash.aiBy', { app: new Intl.ListFormat(currentLanguage()).format([...new Set(open.map((c) => c.app))]) })}
            </Typography>
          </Box>
          {desktop && saveNew}
        </Stack>
      )}
      {failed > 0 && <Typography variant="body2" color="error" role="alert">{t('dash.aiFailed', { count: failed })}</Typography>}
      {here.map((c) => (
        <Row key={c.id} change={c} book={book} accounts={accounts} state={rows[c.id]} error={errors[c.id]?.error} stale={stale(c.id)}
          direct={direct(c)} busy={savingAll} onSave={() => save(c.id)} onDiscard={() => discard(c.id)} onUndo={() => undo(c.id)} />
      ))}
      <Stack direction="row" sx={{ flexWrap: 'wrap', alignItems: 'center', columnGap: 2.5, rowGap: 1, mt: 1.5, '&:empty': { display: 'none' } }}>
        {!desktop && saveNew}
        {elsewhere.length > 0 && (
          <Link component={RouterLink} to="/waiting" variant="body2" color="textSecondary">
            {otherBooks.length === 1 ? t('dash.aiMore', { count: elsewhere.length, book: otherBooks[0] }) : t('dash.aiMoreBooks', { count: elsewhere.length })}
          </Link>
        )}
      </Stack>
    </Box>
  )
}

function Row({ change, book, accounts, state, error, stale, direct, busy, onSave, onDiscard, onUndo }: {
  change: McpChange; book: Book; accounts: Dashboard['accounts']; state?: State; error: unknown
  stale: boolean; direct: boolean; busy: boolean; onSave: () => void; onDiscard: () => void; onUndo: () => void
}) {
  const { t } = useTranslation()
  const errorText = useErrorText()
  const value = useDraftValue()
  const { now, was, record, person, category, title } = readChange(change)
  const locale = currentLanguage() === 'vi' ? 'vi-VN' : 'en-GB'
  const today = todayIn(book.timezone)
  const day = (on: string) => on === today ? t('txn.today') : on === shiftDay(today, -1) ? t('txn.yesterday')
    : new Intl.DateTimeFormat(locale, { day: 'numeric', month: 'short', timeZone: 'UTC' }).format(new Date(on))
  const changed = was ? FIELDS.filter((f) => (was[f] ?? '') !== (now[f] ?? '')) : []
  const name = now.payee || now.category || person || (now.lending ? now.person : now.name) || was?.name || t(title)
  const about = [
    name === t(title) ? null : t(title),
    now.date && !(record.type === 'account') ? day(now.date).toLocaleLowerCase(locale) : null,
    ...(was ? [new Intl.ListFormat(locale).format(changed.map((f) => t(`assistant.field.${f}`).toLocaleLowerCase(locale)))]
      : record.type === 'account' ? [now.kind && value('kind', now.kind), now.currency]
        : [category ? newCategory(t, category) : now.category, now.to_account ? `${now.account} → ${now.to_account}` : now.account]),
  ].filter(Boolean).join(' · ')
  const field = record.type === 'account' ? 'balance' : 'amount'
  const sign = was || now.lending ? '' : now.type === 'expense' ? '−' : now.type === 'income' || now.type === 'refund' ? '+' : ''
  const amount = !now[field] ? null : was && was[field] !== now[field] ? `${value(field, was[field])} → ${value(field, now[field])}`
    : now.amount_received ? `${value(field, now[field])} → ${value('amount_received', now.amount_received)}` : sign + value(field, now[field])
  const reason = !change.can_save ? t('waiting.viewOnly') : stale ? t('waiting.stale') : error ? errorText(error) : null
  const account = state === 'saved' && !was && record.type === 'transaction' ? accounts.find((a) => a.name === now.account) : undefined
  const row = { py: 1.25, '& + &': { borderTop: 1, borderColor: 'divider' } }

  if (state === 'discarded') {
    return (
      <Stack direction="row" role="status" sx={{ ...row, justifyContent: 'space-between', alignItems: 'center', gap: 2 }}>
        <Typography variant="body2">{t('dash.aiDiscarded', { name })}</Typography>
        <Button onClick={onUndo}>{t('dash.aiUndo')}</Button>
      </Stack>
    )
  }
  return (
    <Box role="group" aria-label={name} sx={{ ...row, display: 'grid', alignItems: 'center', columnGap: 2, rowGap: 0.5,
      gridTemplateColumns: { xs: 'minmax(0, 1fr) auto', md: 'minmax(0, 1fr) auto minmax(180px, auto)' } }}>
      <Box sx={{ minWidth: 0, overflowWrap: 'anywhere' }}>
        <Typography>{name}</Typography>
        {now.note && (
          <Typography variant="body2" color="textSecondary" sx={{ whiteSpace: 'pre-wrap' }}>{t('assistant.field.note')}: {now.note}</Typography>
        )}
        {state === 'saved' ? (
          <Typography variant="body2" color="textSecondary" role="status">
            {t('dash.aiSaved')}
            {account && <> · {t('dash.aiBalance', { account: account.name })} <Money amount={account.balance} currency={account.currency} kind="balance" quiet /></>}
          </Typography>
        ) : (
          <>
            <Typography variant="body2" color="textSecondary">{about}</Typography>
            {reason && <Typography variant="body2" color="error">{reason}</Typography>}
          </>
        )}
      </Box>
      <Typography sx={{ justifySelf: 'end', alignSelf: { xs: 'start', md: 'center' }, fontVariantNumeric: 'tabular-nums',
        color: sign === '−' ? 'error.main' : 'text.primary' }}>{state === 'saved' ? null : amount}</Typography>
      <Stack direction="row" spacing={1} sx={{ gridColumn: { xs: '1 / -1', md: 'auto' }, justifyContent: { xs: 'flex-end', md: 'flex-start' } }}>
        {state === 'saved' ? <Button component={RouterLink} to={`/books/${book.id}/${PAGES[record.type]}`}>{t('dash.aiOpen')}</Button> : (
          <>
            {direct && change.can_save && !stale && (
              <Button variant="outlined" loading={state === 'saving'} disabled={busy} onClick={onSave}>{t('assistant.save')}</Button>
            )}
            {!direct && change.can_save && !stale && (
              <Button variant="outlined" component={RouterLink} to={`/waiting/${change.id}`}>{t('dash.aiReview')}</Button>
            )}
            {(direct || !change.can_save || stale) && (
              <Button sx={{ color: 'text.secondary' }} disabled={state === 'saving' || busy} onClick={onDiscard}>{t('waiting.discard')}</Button>
            )}
          </>
        )}
      </Stack>
    </Box>
  )
}
