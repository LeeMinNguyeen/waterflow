import Alert from '@mui/material/Alert'
import Button from '@mui/material/Button'
import Stack from '@mui/material/Stack'
import Typography from '@mui/material/Typography'
import { useQuery } from '@tanstack/react-query'
import { useState } from 'react'
import { useTranslation } from 'react-i18next'
import { host, useAi, useAiChanged } from '../lib/ai'
import { api, send, type AiProvider, type AssistantStatus } from '../lib/api'
import { AiKeyForm } from './AiKeyForm'
import { useErrorText } from './errors'
import { FormSection } from './Page'
import { Row, Rows } from './Rows'

export function OwnAiKey({ bookId }: { bookId?: string }) {
  const { t } = useTranslation()
  const errorText = useErrorText()
  const ai = useAi()
  const changed = useAiChanged()
  const [replacing, setReplacing] = useState(false)
  const [state, setState] = useState<{ error?: unknown; busy?: boolean }>({})
  if (ai.isError && !ai.data) return <Alert severity="error">{errorText(ai.error)}</Alert>
  if (!ai.data) return null
  const { providers, server, own_key: own, monthly_limit } = ai.data
  const provider = providers.find((p) => p.id === own?.provider_id)

  async function remove() {
    setState({ busy: true })
    try {
      await send('DELETE', '/v1/ai/key')
      setReplacing(false)
      await changed()
      setState({})
    } catch (error) {
      setState({ error })
    }
  }
  const save = async (provider_id: string, key: string) => {
    await send('PUT', '/v1/ai/key', { provider_id, key, confirmed: true })
    await changed()
    setReplacing(false)
  }
  const removeButton = <Button color="error" disabled={state.busy} onClick={remove}>{t('aiKey.remove')}</Button>
  const saved = (p: AiProvider, detail: string) => (
    <Rows>
      <Row title={p.name} detail={detail}>
        {!server && own?.usable && !replacing && <Button sx={{ color: 'primary.main' }} onClick={() => setReplacing(true)}>{t('aiKey.replace')}</Button>}
        {removeButton}
      </Row>
    </Rows>
  )
  const form = (
    <AiKeyForm providers={providers} initial={own?.provider_id} confirmText={t('aiKey.confirm')} onSave={save}
      onCancel={replacing ? () => setReplacing(false) : undefined} />
  )

  let body
  if (!providers.length) body = <Typography variant="body2">{t('aiKey.noProvider')}</Typography>
  else if (server) {
    body = (
      <>
        {server.usable ? <Typography variant="body2">{t('aiKey.serverUsed')}</Typography>
          : <Alert severity="warning">{t('aiKey.serverUnreadable')}</Alert>}
        {bookId ? <Asked bookId={bookId} /> : <Typography variant="body2" color="textSecondary">{t('aiKey.limit', { limit: monthly_limit })}</Typography>}
        {provider && saved(provider, t('aiKey.unused'))}
      </>
    )
  } else if (own && provider && own.usable) {
    body = <>{saved(provider, t('aiKey.own', { host: host(provider.base_url) }))}{replacing && form}</>
  } else if (own && provider) {
    body = (
      <>
        {saved(provider, t('aiKey.own', { host: host(provider.base_url) }))}
        <Alert severity="warning">{t('aiKey.unreadable')}</Alert>
        {replacing ? form : <Button variant="contained" sx={{ alignSelf: 'start' }} onClick={() => setReplacing(true)}>{t('aiKey.enterAgain')}</Button>}
      </>
    )
  } else {
    body = <><Typography variant="body2">{t('aiKey.needed')}</Typography>{form}</>
  }

  return (
    <FormSection title={t('aiKey.title')}>
      <Stack spacing={2}>
        {body}
        {state.error ? <Alert severity="error">{errorText(state.error)}</Alert> : null}
      </Stack>
    </FormSection>
  )
}

function Asked({ bookId }: { bookId: string }) {
  const { t } = useTranslation()
  const status = useQuery({ queryKey: ['books', bookId, 'assistant', 'status'], queryFn: () => api<AssistantStatus>(`/v1/books/${bookId}/assistant`) })
  if (!status.data) return null
  return <Typography variant="body2" color="textSecondary">{t('aiKey.asked', { used: status.data.questions_used, limit: status.data.monthly_limit })}</Typography>
}
