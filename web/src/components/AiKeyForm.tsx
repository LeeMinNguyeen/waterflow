import Alert from '@mui/material/Alert'
import Box from '@mui/material/Box'
import Button from '@mui/material/Button'
import Checkbox from '@mui/material/Checkbox'
import FormControlLabel from '@mui/material/FormControlLabel'
import MenuItem from '@mui/material/MenuItem'
import Stack from '@mui/material/Stack'
import TextField from '@mui/material/TextField'
import Typography from '@mui/material/Typography'
import { useState, type FormEvent } from 'react'
import { useTranslation } from 'react-i18next'
import { host } from '../lib/ai'
import type { AiProvider } from '../lib/api'
import { useErrorText } from './errors'
import { primary } from './quiet'

type Props = {
  providers: AiProvider[]
  initial?: string
  confirmText: string
  optional?: (providerId: string) => boolean // the server's key: a model on the operator's network needs none
  onSave: (providerId: string, key: string) => Promise<unknown>
  onCancel?: () => void
  saveLabel?: string
}

export function AiKeyForm({ providers, initial, confirmText, optional, onSave, onCancel, saveLabel }: Props) {
  const { t } = useTranslation()
  const errorText = useErrorText()
  const [chosen, setChosen] = useState(initial ?? providers[0].id)
  const provider = providers.find((p) => p.id === chosen) ?? providers[0]
  // The key and the tick belong to one provider: the list can change under the form, and a key must not move with it.
  const [typed, setTyped] = useState({ for: provider.id, key: '' })
  const [ticked, setTicked] = useState<string | null>(null)
  const key = typed.for === provider.id ? typed.key : ''
  const understood = ticked === provider.id
  const mayBeEmpty = !!optional?.(provider.id)
  const setKey = (value: string) => setTyped({ for: provider.id, key: value })
  const [state, setState] = useState<{ error?: unknown; busy?: boolean }>({})
  const ready = understood && (mayBeEmpty || !!key.trim())

  async function submit(e: FormEvent) {
    e.preventDefault()
    if (!ready) return
    setState({ busy: true })
    try {
      await onSave(provider.id, key.trim())
      setKey('')
      setState({})
    } catch (error) {
      setState({ error })
    }
  }

  return (
    <Stack component="form" spacing={2} onSubmit={submit} sx={{ maxWidth: 480 }}>
      <TextField select size="small" label={t('aiKey.provider')} value={provider.id}
        onChange={(e) => { setChosen(e.target.value); setTicked(null); setTyped({ for: e.target.value, key: '' }) }}>
        {providers.map((p) => <MenuItem key={p.id} value={p.id}>{p.name}</MenuItem>)}
      </TextField>
      <TextField size="small" type="password" label={t('aiKey.key')} value={key} onChange={(e) => setKey(e.target.value)}
        helperText={t(mayBeEmpty ? 'aiKey.goesToOptional' : 'aiKey.goesTo', { host: host(provider.base_url) })}
        slotProps={{ htmlInput: { autoComplete: 'new-password', maxLength: 500 } }} />
      <Box>
        <Typography variant="body2" sx={{ fontWeight: 600, mb: 0.5 }}>{t('aiKey.before')}</Typography>
        <Typography variant="body2">{t('aiKey.sent')}</Typography>
        <Typography variant="body2" sx={{ mt: 1 }}>{t('aiKey.kept')}</Typography>
      </Box>
      <FormControlLabel control={<Checkbox checked={understood} onChange={(e) => setTicked(e.target.checked ? provider.id : null)} />}
        label={<Typography variant="body2">{confirmText}</Typography>} />
      {state.error ? <Alert severity="error">{errorText(state.error)}</Alert> : null}
      <Button type="submit" variant="contained" loading={state.busy} disabled={!ready} sx={primary}>{saveLabel ?? t('aiKey.save')}</Button>
      {onCancel && <Button sx={primary} disabled={state.busy} onClick={onCancel}>{t('common.cancel')}</Button>}
    </Stack>
  )
}
