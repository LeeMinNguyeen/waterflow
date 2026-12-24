import Alert from '@mui/material/Alert'
import Box from '@mui/material/Box'
import Button from '@mui/material/Button'
import CircularProgress from '@mui/material/CircularProgress'
import Stack from '@mui/material/Stack'
import Typography from '@mui/material/Typography'
import { useQuery } from '@tanstack/react-query'
import { useState } from 'react'
import { Trans, useTranslation } from 'react-i18next'
import { useSearchParams } from 'react-router'
import { useErrorText } from '../components/errors'
import { McpAbilities, McpBookChecks } from '../components/McpParts'
import { api, send, type McpConsent } from '../lib/api'
import { useMe } from '../lib/queries'

const ASKED = ['client_id', 'redirect_uri', 'response_type', 'code_challenge', 'code_challenge_method', 'state', 'resource']

// The page an AI app opens to ask which books it may read.
export function Connect() {
  const { t } = useTranslation()
  const errorText = useErrorText()
  const me = useMe()
  const [params] = useSearchParams()
  const request = Object.fromEntries([...params].filter(([k]) => ASKED.includes(k)))
  const consent = useQuery({
    queryKey: ['mcp', 'consent', request], queryFn: () => api<McpConsent>(`/v1/oauth/authorize?${new URLSearchParams(request)}`),
    retry: false, refetchOnWindowFocus: false, refetchInterval: false,
  })
  const [chosen, setChosen] = useState<string[]>([])
  const [state, setState] = useState<{ error?: unknown; busy?: boolean }>({})

  async function answer(approve: boolean) {
    setState({ busy: true })
    try {
      const r = await send<{ redirect: string }>('POST', '/v1/oauth/authorize', { ...request, approve, books: approve ? chosen : [] })
      window.location.assign(r.redirect)
    } catch (error) {
      setState({ error })
    }
  }

  const { app, sends_to: host, books } = consent.data ?? { app: '', sends_to: '', books: [] }
  return (
    <Stack spacing={3} sx={{ maxWidth: 440, mx: 'auto', px: 3, pt: 5, pb: 3, minHeight: '100dvh' }}>
      <Stack direction="row" sx={{ justifyContent: 'space-between', alignItems: 'center' }}>
        <Typography sx={{ fontWeight: 600, fontSize: 15, letterSpacing: '-0.01em' }}>{t('app.name')}</Typography>
        <Typography variant="body2" color="textSecondary">{me.data?.profile.username}</Typography>
      </Stack>
      {consent.isError ? <Alert severity="error">{errorText(consent.error)}</Alert> : !consent.data ? <CircularProgress /> : (
        <>
          <Stack spacing={1}>
            <Typography variant="h1">{t('mcp.allowTitle', { app })}</Typography>
            <Typography variant="body2" color="textSecondary">{t('mcp.allowIntro')}</Typography>
          </Stack>
          <McpBookChecks books={books} chosen={chosen} onChange={setChosen} />
          <McpAbilities />
          <Typography variant="caption" color="textSecondary">{t('mcp.company')}</Typography>
          <Stack spacing={1.5} sx={{ borderTop: 1, borderColor: 'divider', pt: 2, mt: 'auto !important' }}>
            <Box sx={{ fontSize: 13 }}>
              <Trans i18nKey="mcp.goBack" values={{ host, app: app.replace(/[<>]/g, '') }} components={{ b: <strong /> }} />
            </Box>
            {state.error ? <Alert severity="error">{errorText(state.error)}</Alert> : null}
            <Button variant="contained" size="large" loading={state.busy} disabled={!chosen.length} onClick={() => answer(true)}>
              {t('mcp.allow', { app })}
            </Button>
            <Button sx={{ color: 'text.secondary' }} disabled={state.busy} onClick={() => answer(false)}>{t('common.cancel')}</Button>
          </Stack>
        </>
      )}
    </Stack>
  )
}
