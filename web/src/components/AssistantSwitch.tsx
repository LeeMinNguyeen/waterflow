import Alert from '@mui/material/Alert'
import Button from '@mui/material/Button'
import Checkbox from '@mui/material/Checkbox'
import FormControlLabel from '@mui/material/FormControlLabel'
import Typography from '@mui/material/Typography'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { useState } from 'react'
import { useTranslation } from 'react-i18next'
import { api, send, type AssistantStatus } from '../lib/api'
import { useErrorText } from './errors'
import { SwitchRow } from './McpSwitches'
import { FormSection } from './Page'
import { primary } from './quiet'

// For a book's owner.
export function BookAssistant({ bookId }: { bookId: string }) {
  const { t } = useTranslation()
  const errorText = useErrorText()
  const qc = useQueryClient()
  const key = ['books', bookId, 'assistant']
  const status = useQuery({ queryKey: [...key, 'status'], queryFn: () => api<AssistantStatus>(`/v1/books/${bookId}/assistant`) })
  const [asking, setAsking] = useState(false)
  const [understood, setUnderstood] = useState(false)
  const [state, setState] = useState<{ error?: unknown; busy?: boolean }>({})

  const close = () => { setAsking(false); setUnderstood(false) }
  async function save(on: boolean) {
    setState({ busy: true })
    try {
      await send('PUT', `/v1/books/${bookId}/assistant/switch`, { on, confirmed: on })
      await qc.invalidateQueries({ queryKey: key })
      close()
      setState({})
    } catch (error) {
      setState({ error })
    }
  }

  if (status.isError && !status.data) return <Alert severity="error">{errorText(status.error)}</Alert>
  if (!status.data) return null
  const { on } = status.data
  return (
    <FormSection>
      <SwitchRow label={t('assistantSwitch.label')} hint={t('assistantSwitch.hint')} checked={on || asking} disabled={state.busy}
        onChange={(next) => next ? setAsking(true) : on ? void save(false) : close()} />
      {asking && !on && (
        <>
          <Typography variant="body2" sx={{ fontWeight: 600 }}>{t('assistantSwitch.before')}</Typography>
          <Typography variant="body2">{t('assistantSwitch.warning')}</Typography>
          <FormControlLabel control={<Checkbox checked={understood} onChange={(e) => setUnderstood(e.target.checked)} />}
            label={<Typography variant="body2">{t('assistantSwitch.confirm')}</Typography>} />
          <Button variant="contained" loading={state.busy} disabled={!understood} sx={primary} onClick={() => save(true)}>
            {t('assistantSwitch.turnOn')}
          </Button>
          <Button sx={primary} disabled={state.busy} onClick={close}>{t('common.cancel')}</Button>
        </>
      )}
      {state.error ? <Alert severity="error">{errorText(state.error)}</Alert> : null}
    </FormSection>
  )
}
