import Alert from '@mui/material/Alert'
import Button from '@mui/material/Button'
import MenuItem from '@mui/material/MenuItem'
import Stack from '@mui/material/Stack'
import TextField from '@mui/material/TextField'
import Typography from '@mui/material/Typography'
import { useQuery } from '@tanstack/react-query'
import { useState } from 'react'
import { useTranslation } from 'react-i18next'
import { currentLanguage } from '../i18n'
import { aiOptions, sameChoice, useAi, useAiChanged, useAiRun } from '../lib/ai'
import { api, send, type Ai, type AiProvider, type AssistantStatus } from '../lib/api'
import { AiKeyForm } from './AiKeyForm'
import { useErrorText } from './errors'
import { FormSection } from './Page'
import { Row, Rows } from './Rows'

export function OwnAiKey({ bookId }: { bookId?: string }) {
  const { t } = useTranslation()
  const errorText = useErrorText()
  const ai = useAi()
  if (ai.isError && !ai.data) return <Alert severity="error">{errorText(ai.error)}</Alert>
  if (!ai.data) return null
  const { providers, monthly_limit } = ai.data
  const served = providers.filter((p) => p.server_key && p.models.length)
  const names = served.map((p) => p.name).join(', ')
  if (!providers.length) {
    return <FormSection title={t('aiKey.own')}><Typography variant="body2">{t('aiKey.noProvider')}</Typography></FormSection>
  }
  return (
    <>
      {served.length > 0 && (
        <FormSection title={t('aiKey.server')}>
          <Typography variant="body2">{t('aiKey.ready', { names })}</Typography>
          {served.some((p) => !p.server_key!.usable) && <Alert severity="warning">{t('aiKey.serverUnreadable')}</Alert>}
          {bookId ? <Asked bookId={bookId} /> : <Typography variant="body2" color="textSecondary">{t('aiKey.limit', { limit: monthly_limit })}</Typography>}
        </FormSection>
      )}
      <Keys ai={ai.data} />
      <NewChats ai={ai.data} />
    </>
  )
}

type Tested = { ok: boolean; problem: string | null }

function Keys({ ai: { providers, own_keys, own_keys_allowed, monthly_limit } }: { ai: Ai }) {
  const { t } = useTranslation()
  const errorText = useErrorText()
  const changed = useAiChanged()
  const remove = useAiRun()
  const [editing, setEditing] = useState<string | null>(null)
  const [tests, setTests] = useState<Record<string, string | null | undefined>>({}) // the problem's text, null when it worked
  const [testing, setTesting] = useState<string | null>(null)
  // A provider the server uses without a key has no use for one.
  const open = providers.filter((p) => own_keys.some((k) => k.provider_id === p.id)
    || (own_keys_allowed && !(p.server_key && !p.server_key.has_key)))

  async function save(p: AiProvider, key: string) {
    await send('PUT', '/v1/ai/key', { provider_id: p.id, key, confirmed: true, keep_others: true })
    await changed()
    setEditing(null)
    await check(p)
  }

  async function check(p: AiProvider) {
    setTests((all) => ({ ...all, [p.id]: undefined }))
    setTesting(p.id)
    let problem: string | null
    try {
      const result = await send<Tested>('POST', '/v1/ai/key/test', { provider_id: p.id })
      problem = result.problem === 'ai_no_tools' ? t('aiServer.cantRead') : result.problem === 'ai_no_list' ? t('aiKey.noList') : result.problem && t(`errors.${result.problem}`, t('errors.ai_model_failed'))
    } catch (error) {
      problem = errorText(error)
    }
    await changed()
    setTests((all) => ({ ...all, [p.id]: problem }))
    setTesting(null)
  }

  if (!open.length) return null
  return (
    <FormSection title={t('aiKey.own')}>
      <Typography variant="body2" color="textSecondary">{t(own_keys_allowed ? 'aiKey.ownHint' : 'aiKey.ownOff', { limit: monthly_limit })}</Typography>
      <Rows>
        {open.map((p) => {
          const saved = own_keys.find((k) => k.provider_id === p.id)
          const test = tests[p.id]
          return (
            <Row key={p.id} title={p.name} detail={<>
              {!saved ? t(p.server_key ? 'aiKey.serverHas' : 'aiKey.serverLacks')
                : !saved.usable ? t('aiKey.unreadable')
                : t('aiKey.savedOn', { date: new Date(saved.saved_at).toLocaleDateString(currentLanguage(), { day: 'numeric', month: 'short' }) })}
              {saved?.usable && own_keys_allowed && !p.models.length && !saved.models?.length && testing !== p.id
                && <Typography variant="inherit" component="span" sx={{ display: 'block', color: 'warning.main' }}>{t('aiKey.refreshToPick')}</Typography>}
              {testing === p.id && <Typography variant="inherit" component="span" role="status" sx={{ display: 'block' }}>{t('aiKey.testing')}</Typography>}
              {saved && test !== undefined && <Typography variant="inherit" component="span" role="status" sx={{ display: 'block', color: test ? 'error.main' : 'success.main' }}>
                {test ?? t('aiKey.works')}
              </Typography>}
            </>}>
              {own_keys_allowed && !(p.server_key && !p.server_key.has_key) && <Button sx={{ color: 'primary.main' }} disabled={testing !== null} aria-label={t(saved ? 'aiKey.replaceFor' : 'aiKey.addFor', { name: p.name })}
                onClick={() => setEditing(p.id)}>{t(saved ? 'aiKey.replace' : 'aiKey.add')}</Button>}
              {saved && own_keys_allowed && !p.models.length && <Button sx={{ color: 'primary.main' }} disabled={testing !== null}
                aria-label={t('aiKey.refreshFor', { name: p.name })} onClick={() => check(p)}>{t('aiServer.refresh')}</Button>}
              {saved && <Button color="error" disabled={remove.busy} aria-label={t('aiKey.removeFor', { name: p.name })}
                onClick={() => remove.run(() => send('DELETE', `/v1/ai/key?provider_id=${p.id}`))}>{t('aiKey.remove')}</Button>}
            </Row>
          )
        })}
      </Rows>
      {open.filter((p) => p.id === editing && own_keys_allowed).map((p) => (
        <Stack key={p.id} spacing={1}>
          <Typography variant="body2" sx={{ fontWeight: 600 }}>{t('aiKey.yours', { name: p.name })}</Typography>
          <AiKeyForm providers={[p]} confirmText={t('aiKey.confirm')} saveLabel={t('aiKey.saveTest')} onCancel={() => setEditing(null)}
            onSave={(_, key) => save(p, key)} />
        </Stack>
      ))}
      {remove.error ? <Alert severity="error">{errorText(remove.error)}</Alert> : null}
    </FormSection>
  )
}

function NewChats({ ai }: { ai: Ai }) {
  const { t } = useTranslation()
  const errorText = useErrorText()
  const { run, busy, error } = useAiRun()
  const options = aiOptions(ai)
  if (options.length < 2) return null
  const wanted = [ai.choice, ai.default && { ...ai.default, own_key: false }, ai.default && { ...ai.default, own_key: true }]
  const value = wanted.map((w) => options.findIndex((o) => sameChoice(o, w))).find((i) => i >= 0)
    ?? Math.max(options.findIndex((o) => !o.own_key), 0)
  return (
    <FormSection title={t('aiKey.newChats')}>
      <TextField select size="small" label={t('aiServer.model')} value={value} disabled={busy} sx={{ maxWidth: 480 }} helperText={t('aiKey.pickInChat')}
        onChange={(e) => {
          const { provider_id, model, own_key } = options[Number(e.target.value)]
          void run(() => send('PUT', '/v1/ai/choice', { provider_id, model, own_key }))
        }}>
        {options.map((o, i) => (
          <MenuItem key={`${o.provider_id} ${o.model} ${o.own_key}`} value={i}>
            {o.model} · {o.provider}, {t(o.own_key ? 'assistant.yourKey' : 'assistant.serverKey')}
          </MenuItem>
        ))}
      </TextField>
      {error ? <Alert severity="error">{errorText(error)}</Alert> : null}
    </FormSection>
  )
}

function Asked({ bookId }: { bookId: string }) {
  const { t } = useTranslation()
  const status = useQuery({ queryKey: ['books', bookId, 'assistant', 'status'], queryFn: () => api<AssistantStatus>(`/v1/books/${bookId}/assistant`) })
  if (!status.data) return null
  return <Typography variant="body2" color="textSecondary">{t('aiKey.asked', { used: status.data.questions_used, limit: status.data.monthly_limit })}</Typography>
}
