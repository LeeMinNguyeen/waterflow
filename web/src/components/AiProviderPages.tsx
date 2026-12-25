import ChevronLeftIcon from '@mui/icons-material/ChevronLeft'
import Alert from '@mui/material/Alert'
import Box from '@mui/material/Box'
import Button from '@mui/material/Button'
import Checkbox from '@mui/material/Checkbox'
import Chip from '@mui/material/Chip'
import FormControlLabel from '@mui/material/FormControlLabel'
import Stack from '@mui/material/Stack'
import TextField from '@mui/material/TextField'
import Typography from '@mui/material/Typography'
import { useState, type FormEvent } from 'react'
import { useTranslation } from 'react-i18next'
import { useAiChanged, useAiRun } from '../lib/ai'
import { ApiError, send, type Ai, type AiProvider } from '../lib/api'
import { AiKeyForm } from './AiKeyForm'
import { AiModelPicker } from './AiModelPicker'
import { useErrorText } from './errors'
import { FormSection } from './Page'
import { primary, quiet } from './quiet'
import { Row, Rows } from './Rows'

const PRESETS = [
  ['Groq', 'https://api.groq.com/openai/v1'],
  ['Gemini', 'https://generativelanguage.googleapis.com/v1beta/openai'],
  ['OpenAI', 'https://api.openai.com/v1'],
  ['OpenRouter', 'https://openrouter.ai/api/v1'],
  ['Ollama', ''],
  ['', ''],
] as const

function Back({ title, onClick }: { title: string; onClick: () => void }) {
  const { t } = useTranslation()
  return (
    <Box>
      <Button startIcon={<ChevronLeftIcon />} color="inherit" sx={{ ...quiet, color: 'text.secondary' }} onClick={onClick}>{t('settings.aiProviders')}</Button>
      <Typography variant="h2">{title}</Typography>
    </Box>
  )
}

function useProviderError() {
  const { t } = useTranslation()
  const errorText = useErrorText()
  return (error: unknown) => error instanceof ApiError && error.code === 'name_taken' ? t('aiServer.nameTaken') : errorText(error)
}

type Draft = { name: string; base_url: string; key: string; forAll: boolean }

export function AddProvider({ onBack, onAdded }: { onBack: () => void; onAdded: (id: string, keyError?: unknown) => void }) {
  const { t } = useTranslation()
  const errorText = useProviderError()
  const changed = useAiChanged()
  const [draft, setDraft] = useState<Draft>({ name: '', base_url: '', key: '', forAll: false })
  const [preset, setPreset] = useState<string | null>(null)
  const [step, setStep] = useState(1)
  const [state, setState] = useState<{ error?: unknown; busy?: boolean }>({})
  const set = (over: Partial<Draft>) => setDraft((d) => ({ ...d, ...over }))
  const name = draft.name.trim(), base_url = draft.base_url.trim(), key = draft.key.trim()

  async function save(models: string[]) {
    setState({ busy: true })
    let id: string
    try {
      id = (await send<AiProvider>('POST', '/v1/admin/ai/providers', { name, base_url, models })).id
    } catch (error) {
      setState({ error })
      return
    }
    let keyError: unknown
    if (draft.forAll) {
      try {
        await send('PUT', `/v1/admin/ai/providers/${id}/key`, { key: key || undefined, confirmed: true })
      } catch (error) {
        keyError = error
      }
    }
    await changed()
    onAdded(id, keyError)
  }

  return (
    <>
      <Back title={t('aiServer.add')} onClick={step === 2 ? () => setStep(1) : onBack} />
      <Typography variant="body2" color="textSecondary">{t('aiServer.step', { step })}</Typography>
      {step === 2 ? (
        <>
          <Typography variant="body2" sx={{ fontWeight: 600 }}>{t('aiServer.allowTitle', { name })}</Typography>
          <AiModelPicker target={{ base_url, key: key || undefined }} cacheKey={base_url} allowed={[]} sendsKey={!!key} busy={state.busy}
            saveLabel={(count) => t('aiServer.allow', { count })} optional={!draft.forAll} onSave={save} />
          {state.error ? <Alert severity="error">{errorText(state.error)}</Alert> : null}
        </>
      ) : (
        <Stack component="form" spacing={2} sx={{ maxWidth: 480 }} onSubmit={(e: FormEvent) => { e.preventDefault(); setStep(2) }}>
          <Stack direction="row" sx={{ flexWrap: 'wrap', gap: 1 }}>
            {PRESETS.map(([label, url]) => (
              <Chip key={label} label={label || t('aiServer.other')} variant="outlined" color={preset === label ? 'primary' : 'default'}
                aria-pressed={preset === label} onClick={() => { setPreset(label); set({ name: label, base_url: url, key: '', forAll: false }) }} />
            ))}
          </Stack>
          <TextField size="small" required label={t('aiServer.name')} value={draft.name} onChange={(e) => set({ name: e.target.value })}
            slotProps={{ htmlInput: { maxLength: 60 } }} />
          <TextField size="small" required label={t('aiServer.address')} value={draft.base_url} onChange={(e) => set({ base_url: e.target.value, key: '', forAll: false })}
            helperText={t('aiServer.addressFixed')} slotProps={{ htmlInput: { maxLength: 200, inputMode: 'url', autoCapitalize: 'none' } }} />
          <TextField size="small" type="password" label={t('aiServer.keyOptional')} value={draft.key} onChange={(e) => set({ key: e.target.value, forAll: false })}
            helperText={t('aiServer.keyHint')} slotProps={{ htmlInput: { autoComplete: 'new-password', maxLength: 500 } }} />
          <FormControlLabel control={<Checkbox checked={draft.forAll} onChange={(e) => set({ forAll: e.target.checked })} />}
            label={<Typography variant="body2">{t(key ? 'aiServer.confirm' : 'aiServer.noKeyForAll')}</Typography>} />
          {(draft.forAll || key) && <Typography variant="body2" color="textSecondary">{t('aiKey.sent')} {key && t('aiKey.kept')}</Typography>}
          <Button type="submit" variant="contained" sx={primary} disabled={!name || !base_url || (!!key && !draft.forAll)}>{t('aiServer.getModels')}</Button>
        </Stack>
      )}
    </>
  )
}

export function ManageProvider({ ai, provider, keyError, onDone }: { ai: Ai; provider: AiProvider; keyError?: unknown; onDone: () => void }) {
  const { t } = useTranslation()
  const errorText = useProviderError()
  const changed = useAiChanged()
  const removeKey = useAiRun()
  const save = useAiRun()
  const rename = useAiRun()
  const remove = useAiRun()
  const [keying, setKeying] = useState(false)
  const [keyed, setKeyed] = useState(0) // a new key makes the list and test results stale
  const [addError, setAddError] = useState(keyError)
  const [renaming, setRenaming] = useState<string | null>(null)
  const [deleting, setDeleting] = useState(false)
  const url = `/v1/admin/ai/providers/${provider.id}`
  const key = provider.server_key
  const sendsKey = !!key?.has_key && key.usable
  return (
    <>
      <Back title={provider.name} onClick={onDone} />
      <Typography variant="body2" color="textSecondary" sx={{ wordBreak: 'break-all' }}>{provider.base_url}</Typography>
      {renaming === null ? <Button sx={{ ...quiet, alignSelf: 'start', color: 'primary.main' }} onClick={() => setRenaming(provider.name)}>{t('aiServer.rename')}</Button> : (
        <Stack component="form" direction="row" spacing={1} sx={{ maxWidth: 480 }} onSubmit={(e: FormEvent) => {
          e.preventDefault()
          void rename.run(() => send('PATCH', url, { name: renaming.trim() }), () => setRenaming(null))
        }}>
          <TextField size="small" required label={t('aiServer.name')} value={renaming} onChange={(e) => setRenaming(e.target.value)} sx={{ flex: 1 }}
            slotProps={{ htmlInput: { maxLength: 60 } }} />
          <Button type="submit" variant="outlined" loading={rename.busy} disabled={!renaming.trim()}>{t('profile.save')}</Button>
        </Stack>
      )}
      {rename.error ? <Alert severity="error">{errorText(rename.error)}</Alert> : null}
      <FormSection title={t('aiServer.serverKey')}>
        {key && !keying ? (
          <Rows>
            <Row title={t(key.has_key ? 'aiServer.keySaved' : 'aiServer.noKey')} detail={t('aiServer.serverHint', { name: provider.name })}>
              {key.usable && <Button sx={{ color: 'primary.main' }} onClick={() => setKeying(true)}>{t('aiKey.replace')}</Button>}
              <Button color="error" disabled={removeKey.busy} onClick={() => removeKey.run(() => send('DELETE', `${url}/key`))}>{t('aiKey.remove')}</Button>
            </Row>
          </Rows>
        ) : null}
        {key && !key.usable && <Alert severity="warning">{t('aiServer.unreadable')}</Alert>}
        {keying ? (
          <AiKeyForm providers={[provider]} confirmText={t('aiServer.confirm')} optional={() => !key?.has_key} onCancel={() => setKeying(false)}
            onSave={async (_, value) => {
              try {
                await send('PUT', `${url}/key`, { key: value || undefined, confirmed: true })
              } finally {
                await changed()
              }
              setKeying(false)
              setKeyed((n) => n + 1)
              setAddError(undefined)
            }} />
        ) : !key || !key.usable ? (
          <Button variant="outlined" sx={{ alignSelf: 'start' }} onClick={() => setKeying(true)}>{t(key ? 'aiKey.enterAgain' : 'aiServer.setKey')}</Button>
        ) : null}
        {addError && !key ? <Alert severity="error">{errorText(addError)}</Alert> : null}
        {removeKey.error ? <Alert severity="error">{errorText(removeKey.error)}</Alert> : null}
      </FormSection>
      <FormSection title={t('aiServer.allowedModels')}>
        <Typography variant="body2" color="textSecondary">{t('aiServer.allowedHint')}</Typography>
        {key && !provider.models.length && <Alert severity="warning">{t('aiServer.tickFirst')}</Alert>}
        <AiModelPicker key={`${provider.id} ${sendsKey} ${keyed}`} target={{ provider_id: provider.id }} cacheKey={`${provider.id} ${sendsKey} ${keyed}`} allowed={provider.models}
          defaultModel={ai.default?.provider_id === provider.id ? ai.default.model : undefined} sendsKey={sendsKey} busy={save.busy}
          saveLabel={(count) => t('aiServer.saveModels', { count })} optional={!key} onSave={(models) => save.run(() => send('PUT', `${url}/models`, { models }))} />
        {save.error ? <Alert severity="error">{errorText(save.error)}</Alert> : null}
      </FormSection>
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
