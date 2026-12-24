import ChevronLeftIcon from '@mui/icons-material/ChevronLeft'
import Alert from '@mui/material/Alert'
import Box from '@mui/material/Box'
import Button from '@mui/material/Button'
import Stack from '@mui/material/Stack'
import TextField from '@mui/material/TextField'
import Typography from '@mui/material/Typography'
import { useState, type FormEvent } from 'react'
import { useTranslation } from 'react-i18next'
import { AiKeyForm } from '../components/AiKeyForm'
import { useErrorText } from '../components/errors'
import { ServerAiApps } from '../components/McpSwitches'
import { FormSection } from '../components/Page'
import { primary, quiet } from '../components/quiet'
import { Row, Rows } from '../components/Rows'
import { host, useAi, useAiChanged } from '../lib/ai'
import { ApiError, send, type Ai, type AiProvider } from '../lib/api'

type View = { name: 'list' } | { name: 'add' } | { name: 'edit'; id: string } | { name: 'key' }
type State = { error?: unknown; busy?: boolean }

// A call, then fresh settings; the error stays with whoever made it.
function useRun() {
  const changed = useAiChanged()
  const [state, setState] = useState<State>({})
  async function run(call: () => Promise<unknown>, done?: () => void) {
    setState({ busy: true })
    try {
      await call()
      await changed()
      setState({})
      done?.()
    } catch (error) {
      await changed()
      setState({ error })
    }
  }
  return { ...state, run }
}

export function AiProviders() {
  const errorText = useErrorText()
  const ai = useAi()
  const [view, setView] = useState<View>({ name: 'list' })
  const list = () => setView({ name: 'list' })
  if (ai.isError && !ai.data) return <Alert severity="error">{errorText(ai.error)}</Alert>
  if (!ai.data) return null
  const edited = view.name === 'edit' ? ai.data.providers.find((p) => p.id === view.id) : undefined
  if (view.name === 'add') return <AddProvider onDone={list} />
  if (edited) return <EditProvider provider={edited} onDone={list} />
  if (view.name === 'key' && ai.data.providers.length) return <ServerKey ai={ai.data} onDone={list} />
  return (
    <>
      <Providers ai={ai.data} onAdd={() => setView({ name: 'add' })} onEdit={(id) => setView({ name: 'edit', id })} />
      <Server ai={ai.data} onKey={() => setView({ name: 'key' })} />
      <ServerAiApps />
    </>
  )
}

function Providers({ ai: { providers, server }, onAdd, onEdit }: { ai: Ai; onAdd: () => void; onEdit: (id: string) => void }) {
  const { t } = useTranslation()
  // A test sends the server's key only to the server's provider.
  const keyFor = (p: AiProvider) => server?.provider_id === p.id && server.has_key && server.usable
  return (
    <FormSection title={t('aiServer.providers')}>
      {providers.length ? <Rows>{providers.map((p) => <ProviderRow key={`${p.id} ${p.model} ${keyFor(p)}`} provider={p} sendsKey={keyFor(p)} onEdit={() => onEdit(p.id)} />)}</Rows>
        : <Typography variant="body2">{t('aiServer.none')}</Typography>}
      <Button variant="outlined" sx={{ alignSelf: 'start' }} onClick={onAdd}>{t('aiServer.add')}</Button>
    </FormSection>
  )
}

function ProviderRow({ provider, sendsKey, onEdit }: { provider: AiProvider; sendsKey: boolean; onEdit: () => void }) {
  const { t } = useTranslation()
  const errorText = useErrorText()
  const [test, setTest] = useState<{ busy?: boolean; ok?: boolean; problem?: string | null; error?: unknown }>({})
  async function check() {
    setTest({ busy: true })
    try {
      setTest(await send<{ ok: boolean; problem: string | null }>('POST', `/v1/admin/ai/providers/${provider.id}/test`, {}))
    } catch (error) {
      setTest({ error })
    }
  }
  return (
    <Row title={provider.name} detail={
      <>
        {provider.model} · {host(provider.base_url)}
        <Box component="span" role="status" sx={{ display: 'block', color: test.ok ? 'success.main' : 'error.main' }}>
          {test.ok ? t('aiServer.answered') : test.problem === 'ai_key_refused' && !sendsKey ? t('aiServer.testNoKey') : test.problem ? t(`errors.${test.problem}`, t('errors.ai_model_failed')) : test.error ? errorText(test.error) : null}
        </Box>
      </>
    }>
      <Button sx={{ color: 'primary.main' }} loading={test.busy} onClick={check}>{t('aiServer.test')}</Button>
      <Button sx={{ color: 'primary.main' }} onClick={onEdit}>{t('aiServer.edit')}</Button>
    </Row>
  )
}

function Back({ title, onClick }: { title: string; onClick: () => void }) {
  const { t } = useTranslation()
  return (
    <Box>
      <Button startIcon={<ChevronLeftIcon />} color="inherit" sx={{ ...quiet, color: 'text.secondary' }} onClick={onClick}>{t('settings.aiProviders')}</Button>
      <Typography variant="h2">{title}</Typography>
    </Box>
  )
}

function fields(e: FormEvent<HTMLFormElement>) {
  e.preventDefault()
  return Object.fromEntries([...new FormData(e.currentTarget)].map(([k, v]) => [k, String(v).trim()]))
}

function useProviderError() {
  const { t } = useTranslation()
  const errorText = useErrorText()
  return (error: unknown) => error instanceof ApiError && error.code === 'name_taken' ? t('aiServer.nameTaken') : errorText(error)
}

function AddProvider({ onDone }: { onDone: () => void }) {
  const { t } = useTranslation()
  const errorText = useProviderError()
  const { run, busy, error } = useRun()
  return (
    <>
      <Back title={t('aiServer.add')} onClick={onDone} />
      <Stack component="form" spacing={2} sx={{ maxWidth: 480 }} onSubmit={(e: FormEvent<HTMLFormElement>) => {
        const body = fields(e)
        void run(() => send('POST', '/v1/admin/ai/providers', body), onDone)
      }}>
        <TextField size="small" required name="name" label={t('aiServer.name')} slotProps={{ htmlInput: { maxLength: 60 } }} />
        <TextField size="small" required name="base_url" label={t('aiServer.address')} slotProps={{ htmlInput: { maxLength: 200, inputMode: 'url', autoCapitalize: 'none' } }} />
        <TextField size="small" required name="model" label={t('aiServer.model')} helperText={t('aiServer.addressFixed')}
          slotProps={{ htmlInput: { maxLength: 200, autoCapitalize: 'none' } }} />
        {error ? <Alert severity="error">{errorText(error)}</Alert> : null}
        <Button type="submit" variant="contained" loading={busy} sx={primary}>{t('aiServer.add')}</Button>
      </Stack>
    </>
  )
}

function EditProvider({ provider, onDone }: { provider: AiProvider; onDone: () => void }) {
  const { t } = useTranslation()
  const errorText = useProviderError()
  const save = useRun()
  const remove = useRun()
  const [deleting, setDeleting] = useState(false)
  const url = `/v1/admin/ai/providers/${provider.id}`
  return (
    <>
      <Back title={provider.name} onClick={onDone} />
      <Stack component="form" spacing={2} sx={{ maxWidth: 480 }} onSubmit={(e: FormEvent<HTMLFormElement>) => {
        const body = fields(e)
        void save.run(() => send('PATCH', url, body), onDone)
      }}>
        <TextField size="small" required name="name" label={t('aiServer.name')} defaultValue={provider.name} slotProps={{ htmlInput: { maxLength: 60 } }} />
        <TextField size="small" required name="model" label={t('aiServer.model')} defaultValue={provider.model} slotProps={{ htmlInput: { maxLength: 200 } }} />
        <Box>
          <Typography variant="body2" color="textSecondary">{t('aiServer.address')}</Typography>
          <Typography variant="body2" sx={{ wordBreak: 'break-all' }}>{provider.base_url}</Typography>
          <Typography variant="caption" color="textSecondary">{t('aiServer.cantChange')}</Typography>
        </Box>
        {save.error ? <Alert severity="error">{errorText(save.error)}</Alert> : null}
        <Button type="submit" variant="contained" loading={save.busy} sx={primary}>{t('profile.save')}</Button>
      </Stack>
      <FormSection>
        {deleting ? (
          <>
            <Typography variant="body2" sx={{ fontWeight: 600 }}>{t('aiServer.deleteTitle', { name: provider.name })}</Typography>
            <Typography variant="body2">{t('aiServer.deleteText')}</Typography>
            <Button variant="contained" color="error" sx={primary} loading={remove.busy} onClick={() => remove.run(() => send('DELETE', url), onDone)}>
              {t('aiServer.delete')}
            </Button>
            <Button sx={primary} disabled={remove.busy} onClick={() => setDeleting(false)}>{t('common.cancel')}</Button>
          </>
        ) : <Button color="error" sx={quiet} onClick={() => setDeleting(true)}>{t('aiServer.delete')}</Button>}
        {remove.error ? <Alert severity="error">{errorText(remove.error)}</Alert> : null}
      </FormSection>
    </>
  )
}

function Server({ ai, onKey }: { ai: Ai; onKey: () => void }) {
  const { t } = useTranslation()
  const errorText = useErrorText()
  const remove = useRun()
  const { server, providers } = ai
  const provider = providers.find((p) => p.id === server?.provider_id)
  return (
    <>
      <FormSection title={t('aiServer.serverKey')}>
        {!providers.length ? <Typography variant="body2" color="textSecondary">{t('aiServer.addFirst')}</Typography> : (
          <>
            <Typography variant="body2" color="textSecondary">{t('aiServer.serverHint')}</Typography>
            {server && provider ? (
              <Rows>
                <Row title={provider.name} detail={t(server.has_key ? 'aiServer.keySaved' : 'aiServer.noKey')}>
                  {server.usable && <Button sx={{ color: 'primary.main' }} onClick={onKey}>{t('aiKey.replace')}</Button>}
                  <Button color="error" disabled={remove.busy} onClick={() => remove.run(() => send('DELETE', '/v1/admin/ai/server'))}>{t('aiKey.remove')}</Button>
                </Row>
              </Rows>
            ) : <Button variant="outlined" sx={{ alignSelf: 'start' }} onClick={onKey}>{t('aiServer.setKey')}</Button>}
            {server && !server.usable && (
              <>
                <Alert severity="warning">{t('aiServer.unreadable')}</Alert>
                <Button variant="contained" sx={{ alignSelf: 'start' }} onClick={onKey}>{t('aiKey.enterAgain')}</Button>
              </>
            )}
            {remove.error ? <Alert severity="error">{errorText(remove.error)}</Alert> : null}
          </>
        )}
      </FormSection>
      {server && <Limit key={ai.monthly_limit} limit={ai.monthly_limit} />}
    </>
  )
}

function Limit({ limit }: { limit: number }) {
  const { t } = useTranslation()
  const errorText = useErrorText()
  const { run, busy, error } = useRun()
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

function ServerKey({ ai, onDone }: { ai: Ai; onDone: () => void }) {
  const { t } = useTranslation()
  const changed = useAiChanged()
  return (
    <>
      <Back title={t('aiServer.serverKey')} onClick={onDone} />
      <AiKeyForm providers={ai.providers} initial={ai.server?.provider_id} confirmText={t('aiServer.confirm')} optional={(id) => !(ai.server?.has_key && ai.server.provider_id === id)}
        onSave={async (provider_id, key) => {
          try {
            await send('PUT', '/v1/admin/ai/server', { provider_id, key: key || undefined, confirmed: true })
          } finally {
            await changed()
          }
          onDone()
        }} />
    </>
  )
}
