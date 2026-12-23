import Box from '@mui/material/Box'
import Button from '@mui/material/Button'
import Stack from '@mui/material/Stack'
import Typography from '@mui/material/Typography'
import { useState } from 'react'
import { useTranslation } from 'react-i18next'
import { currentLanguage } from '../i18n'
import { api, send, type AssistantDraft } from '../lib/api'
import { masked, useHideAmounts } from '../lib/hideAmounts'
import { useErrorText } from './errors'

type Shows = Record<string, string | undefined>
const FIELDS = ['amount', 'amount_received', 'date', 'account', 'to_account', 'category', 'payee', 'note', 'name', 'kind', 'currency', 'balance']
const AMOUNTS = ['amount', 'amount_received', 'balance']

export function DraftCard({ bookId, chatId, draft, canSave, onChanged }: {
  bookId: string; chatId: string; draft: AssistantDraft; canSave: boolean; onChanged: () => Promise<unknown>
}) {
  const { t } = useTranslation()
  const errorText = useErrorText()
  const lang = currentLanguage()
  const { hidden } = useHideAmounts()
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<unknown>(null)
  const [kept, setKept] = useState<string | null>(null)

  const steps = draft.steps.map((s, i) => {
    const edit = 'now' in s && s.now ? s : null
    return { now: (edit ? edit.now : s) as Shows, was: (edit?.was ?? null) as Shows | null, record: draft.records[i] }
  })
  const value = (field: string, v?: string) => {
    if (!v) return '—'
    if (field === 'type') return t(`txn.types.${v}`)
    if (field === 'kind') return t(`accounts.kinds.${v}`)
    if (field === 'date') return new Intl.DateTimeFormat(lang === 'vi' ? 'vi-VN' : 'en-GB', { day: 'numeric', month: 'short', year: 'numeric', timeZone: 'UTC' }).format(new Date(v))
    if (!AMOUNTS.includes(field)) return v
    // The server writes 1,234.50.
    const amount = lang === 'vi' ? v.replace(/[.,]/g, (c) => (c === ',' ? '.' : ',')) : v
    return hidden ? masked(amount) : amount
  }
  const name = ({ now, was, record }: (typeof steps)[number]) => {
    const s = was ?? now
    const what = record.type === 'transaction' ? `${value('type', s.type)} ${value('amount', s.amount)}`
      : was ? s.name ?? '' : t(record.type === 'account' ? 'assistant.newAccount' : 'assistant.newPerson', { name: s.name })
    return was ? t('assistant.change', { what }) : what
  }
  const title = name(steps.find((s) => s.now.lending) ?? steps[0])

  const made = draft.records.filter((r) => r.type === 'transaction')
  const gone = (made.length ? made : draft.records).every((r) => r.gone)
  // Accounts can only be closed, not deleted, so a draft that made one has no Undo.
  const undoable = canSave && draft.auto && !gone && draft.records.every((r) => r.type !== 'account')

  async function act(fn: () => Promise<unknown>) {
    setBusy(true)
    setError(null)
    try {
      await fn()
    } catch (err) {
      setError(err)
    }
    await onChanged()
    setBusy(false)
  }
  const save = () => send('POST', `/v1/books/${bookId}/assistant/chats/${chatId}/drafts/${draft.id}/save`)
  // version 1: a record changed since it was saved is left alone.
  const undo = async () => {
    for (let i = draft.records.length - 1; i >= 0; i--) {
      const r = draft.records[i]
      if (r.gone) continue
      // Deleting a person with transactions archives them, whatever they still owe.
      if (r.type === 'contact' && (await api<{ items: unknown[] }>(`/v1/books/${bookId}/transactions?account_id=${r.id}&limit=1`)).items.length)
        setKept(steps[i].now.name!)
      else await send('DELETE', `/v1/books/${bookId}/${r.type === 'contact' ? 'contacts' : 'transactions'}/${r.id}?version=1`)
    }
  }

  return (
    <Box role="group" aria-label={title} sx={{ border: 1, borderColor: 'divider', borderRadius: 2, p: 1.5 }}>
      <Typography sx={{ fontWeight: 600 }}>{title}</Typography>
      {steps.map((step, i) => (
        <Box key={i} sx={{ mt: 0.5 }}>
          {steps.length > 1 && name(step) !== title && <Typography variant="body2">{name(step)}</Typography>}
          {step.now.lending && <Typography variant="body2">{t(`assistant.lending.${step.now.lending}`, { person: step.now.person })}</Typography>}
          <Box sx={{ display: 'grid', gridTemplateColumns: 'max-content minmax(0, 1fr)', columnGap: 1.5, typography: 'body2', overflowWrap: 'anywhere' }}>
            {FIELDS.filter((f) => step.was ? (step.was[f] ?? '') !== (step.now[f] ?? '') : step.now[f] && f !== 'amount' && !(f === 'name' && step.record.type !== 'transaction'))
              .map((f) => (
                <Box key={f} sx={{ display: 'contents' }}>
                  <Box component="span" sx={{ color: 'text.secondary' }}>{t(`assistant.field.${f}`)}</Box>
                  <span>{step.was ? `${value(f, step.was[f])} → ${value(f, step.now[f])}` : value(f, step.now[f])}</span>
                </Box>
              ))}
          </Box>
        </Box>
      ))}
      <Stack direction="row" spacing={1} sx={{ alignItems: 'center', justifyContent: 'flex-end', mt: 1 }}>
        {draft.saved_at && (
          <Typography variant="body2" color="textSecondary">
            {t(gone ? 'assistant.removed' : draft.auto ? 'assistant.savedAuto' : 'assistant.saved')}
          </Typography>
        )}
        {!draft.saved_at && canSave && <Button variant="outlined" loading={busy} onClick={() => act(save)}>{t('assistant.save')}</Button>}
        {undoable && <Button loading={busy} onClick={() => act(undo)}>{t('txn.undo')}</Button>}
      </Stack>
      {kept && <Typography variant="body2" role="status">{t('assistant.kept', { name: kept })}</Typography>}
      {error ? <Typography variant="body2" color="error" role="alert">{errorText(error)}</Typography> : null}
    </Box>
  )
}
