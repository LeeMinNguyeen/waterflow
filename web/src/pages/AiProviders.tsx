import Alert from '@mui/material/Alert'
import Button from '@mui/material/Button'
import FormControlLabel from '@mui/material/FormControlLabel'
import MenuItem from '@mui/material/MenuItem'
import Stack from '@mui/material/Stack'
import Switch from '@mui/material/Switch'
import TextField from '@mui/material/TextField'
import Typography from '@mui/material/Typography'
import { useState, type FormEvent } from 'react'
import { useTranslation } from 'react-i18next'
import { AddProvider, ManageProvider } from '../components/AiProviderPages'
import { useErrorText } from '../components/errors'
import { ServerAiApps } from '../components/McpSwitches'
import { FormSection } from '../components/Page'
import { primary } from '../components/quiet'
import { Row, Rows } from '../components/Rows'
import { host, useAi, useAiRun } from '../lib/ai'
import { send, type Ai, type AiProvider } from '../lib/api'

type View = { name: 'list' } | { name: 'add' } | { name: 'manage'; id: string; keyError?: unknown }

export function AiProviders() {
  const errorText = useErrorText()
  const ai = useAi()
  const [view, setView] = useState<View>({ name: 'list' })
  const list = () => setView({ name: 'list' })
  if (ai.isError && !ai.data) return <Alert severity="error">{errorText(ai.error)}</Alert>
  if (!ai.data) return null
  if (view.name === 'add') return <AddProvider onBack={list} onAdded={(id, keyError) => setView({ name: 'manage', id, keyError })} />
  const managed = view.name === 'manage' ? ai.data.providers.find((p) => p.id === view.id) : undefined
  if (view.name === 'manage' && managed) return <ManageProvider ai={ai.data} provider={managed} keyError={view.keyError} onDone={list} />
  return (
    <>
      <Providers ai={ai.data} onAdd={() => setView({ name: 'add' })} onManage={(id) => setView({ name: 'manage', id })} />
      {ai.data.providers.length > 0 && (
        <>
          <Models ai={ai.data} />
          <Limit key={ai.data.monthly_limit} limit={ai.data.monthly_limit} />
        </>
      )}
      <ServerAiApps />
    </>
  )
}

function Providers({ ai: { providers }, onAdd, onManage }: { ai: Ai; onAdd: () => void; onManage: (id: string) => void }) {
  const { t } = useTranslation()
  const state = ({ server_key: key }: AiProvider) =>
    t(!key ? 'aiServer.noServerKey' : !key.usable ? 'aiServer.keyUnreadable' : key.has_key ? 'aiServer.hasServerKey' : 'aiServer.serverNoKey')
  return (
    <FormSection title={t('aiServer.providers')}>
      {providers.length ? (
        <Rows>
          {providers.map((p) => (
            <Row key={p.id} title={p.name} detail={<>{p.models.length ? t('aiServer.modelCount', { count: p.models.length }) : t(p.server_key ? 'aiServer.noneTicked' : 'aiServer.anyModel')} · {state(p)} · {host(p.base_url)}</>}>
              <Button sx={{ color: 'primary.main' }} onClick={() => onManage(p.id)}>{t('aiServer.manage')}</Button>
            </Row>
          ))}
        </Rows>
      ) : <Typography variant="body2">{t('aiServer.none')}</Typography>}
      <Button variant="outlined" sx={{ alignSelf: 'start' }} onClick={onAdd}>{t('aiServer.add')}</Button>
    </FormSection>
  )
}

function Models({ ai }: { ai: Ai }) {
  const { t } = useTranslation()
  const errorText = useErrorText()
  const { run, busy, error } = useAiRun()
  const options = ai.providers.flatMap((p) => p.models.map((model) => ({ provider_id: p.id, model, label: `${model} · ${p.name}` })))
  const value = options.findIndex((o) => o.provider_id === ai.default?.provider_id && o.model === ai.default.model)
  return (
    <>
      <FormSection title={t('aiServer.defaultModel')}>
        <Typography variant="body2" color="textSecondary">{t('aiServer.defaultHint')}</Typography>
        <TextField select size="small" label={t('aiServer.model')} value={value < 0 ? '' : value} disabled={busy} sx={{ maxWidth: 480 }}
          onChange={(e) => {
            const { provider_id, model } = options[Number(e.target.value)]
            void run(() => send('PUT', '/v1/admin/ai/default', { provider_id, model }))
          }}>
          {options.map((o, i) => <MenuItem key={`${o.provider_id} ${o.model}`} value={i}>{o.label}</MenuItem>)}
        </TextField>
      </FormSection>
      <FormSection title={t('aiServer.ownKeys')}>
        <FormControlLabel control={<Switch checked={ai.own_keys_allowed} disabled={busy}
          onChange={(e) => { const own_keys = e.target.checked; void run(() => send('PATCH', '/v1/admin/ai/server', { own_keys })) }} />}
          label={t('aiServer.ownKeysLabel')} />
        <Typography variant="body2" color="textSecondary">{t('aiServer.ownKeysHint')}</Typography>
        {error ? <Alert severity="error">{errorText(error)}</Alert> : null}
      </FormSection>
    </>
  )
}

function Limit({ limit }: { limit: number }) {
  const { t } = useTranslation()
  const errorText = useErrorText()
  const { run, busy, error } = useAiRun()
  const [text, setText] = useState(String(limit))
  const value = /^\d+$/.test(text.trim()) ? Number(text) : NaN
  const valid = value <= 100000
  return (
    <FormSection title={t('aiServer.limit')}>
      <Stack component="form" spacing={2} sx={{ maxWidth: 480 }} onSubmit={(e: FormEvent) => {
        e.preventDefault()
        if (valid) void run(() => send('PATCH', '/v1/admin/ai/server', { monthly_limit: value }))
      }}>
        <TextField size="small" label={t('aiServer.limitLabel')} value={text} onChange={(e) => setText(e.target.value)} error={!valid}
          helperText={t('aiServer.limitHint')} slotProps={{ htmlInput: { inputMode: 'numeric' } }} />
        {error ? <Alert severity="error">{errorText(error)}</Alert> : null}
        <Button type="submit" variant="outlined" loading={busy} disabled={!valid || value === limit} sx={primary}>{t('profile.save')}</Button>
      </Stack>
    </FormSection>
  )
}
