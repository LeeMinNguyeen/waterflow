import Alert from '@mui/material/Alert'
import Box from '@mui/material/Box'
import Button from '@mui/material/Button'
import Checkbox from '@mui/material/Checkbox'
import FormControlLabel from '@mui/material/FormControlLabel'
import Stack from '@mui/material/Stack'
import TextField from '@mui/material/TextField'
import ToggleButton from '@mui/material/ToggleButton'
import ToggleButtonGroup from '@mui/material/ToggleButtonGroup'
import Typography from '@mui/material/Typography'
import { useQuery } from '@tanstack/react-query'
import { useState } from 'react'
import { useTranslation } from 'react-i18next'
import { send } from '../lib/api'
import { useErrorText } from './errors'
import { primary } from './quiet'
import { Row, Rows } from './Rows'

const SHOWN = 30
const MOST = 100

export type AiTarget = { provider_id: string } | { base_url: string; key?: string }
type Result = { busy?: boolean; ok?: boolean; problem?: string | null; error?: unknown }

type Props = {
  target: AiTarget
  cacheKey: string
  allowed: string[]
  defaultModel?: string
  sendsKey: boolean
  saveLabel: (count: number) => string
  busy?: boolean
  optional?: boolean // may be saved with nothing ticked: all are allowed
  onSave: (models: string[]) => void
}

export function AiModelPicker({ target, cacheKey, allowed, defaultModel, sendsKey, saveLabel, busy, optional, onSave }: Props) {
  const { t } = useTranslation()
  const errorText = useErrorText()
  const list = useQuery({
    queryKey: ['ai-models', cacheKey], gcTime: 0, staleTime: Infinity, retry: false, refetchOnWindowFocus: false, refetchInterval: false,
    queryFn: () => send<{ models: string[]; problem: string | null }>('POST', '/v1/admin/ai/models', target),
  })
  const [ticked, setTicked] = useState(allowed)
  const [added, setAdded] = useState<string[]>([])
  const [only, setOnly] = useState<'all' | 'allowed'>('all')
  const [search, setSearch] = useState('')
  const [adding, setAdding] = useState(false)
  const [name, setName] = useState('')
  const [tests, setTests] = useState<Record<string, Result>>({})

  const problemText = (problem: string) => !sendsKey && problem === 'ai_key_refused' ? t('aiServer.testNoKey')
    : !sendsKey && problem === 'ai_model_failed' ? t('aiServer.testMaybeNoKey') : problem === 'ai_no_tools' ? t('aiServer.cantRead') : t(`errors.${problem}`, t('errors.ai_model_failed'))
  async function test(model: string) {
    setTests((all) => ({ ...all, [model]: { busy: true } }))
    let result: Result
    try {
      result = await send<Result>('POST', '/v1/admin/ai/models/test', { ...target, model })
    } catch (error) {
      result = { error }
    }
    setTests((all) => ({ ...all, [model]: result }))
  }
  function add() {
    const model = name.trim()
    if (!model) return
    setAdded((all) => [...all, model])
    setTicked((all) => all.includes(model) ? all : [...all, model])
    setName('')
  }

  if (list.isPending) return <Typography variant="body2" role="status">{t('aiServer.reading')}</Typography>
  const listed = list.data?.models ?? []
  const names = [...new Set([...allowed, ...added, ...listed, ...ticked])]
  const found = names.filter((n) => (only === 'all' || ticked.includes(n)) && n.toLowerCase().includes(search.trim().toLowerCase()))
  const noList = !listed.length
  return (
    <Stack spacing={1.5} sx={{ maxWidth: 560 }}>
      {list.isError && <Alert severity="error">{errorText(list.error)}</Alert>}
      {list.data?.problem && <Alert severity="info">{list.data.problem === 'ai_no_list' ? t('aiServer.noList') : `${problemText(list.data.problem)} ${t('aiServer.typeNames')}`}</Alert>}
      {optional && <Typography variant="body2" color="textSecondary">{t('aiServer.tickNone')}</Typography>}
      {names.length > 6 && (
        <Stack direction="row" spacing={1} sx={{ flexWrap: 'wrap' }} useFlexGap>
          <ToggleButtonGroup size="small" exclusive value={only} onChange={(_, value) => value && setOnly(value)} sx={{ height: 36 }}>
            <ToggleButton value="all">{t('aiServer.all', { total: names.length })}</ToggleButton>
            <ToggleButton value="allowed">{t('aiServer.allowedCount', { total: ticked.length })}</ToggleButton>
          </ToggleButtonGroup>
          <TextField size="small" placeholder={t('aiServer.search')} value={search} onChange={(e) => setSearch(e.target.value)} sx={{ flex: 1, minWidth: 160 }}
            slotProps={{ htmlInput: { 'aria-label': t('aiServer.search') } }} />
        </Stack>
      )}
      <Rows>
        {found.slice(0, SHOWN).map((model) => {
          const result = tests[model]
          const problem = result?.problem ? problemText(result.problem) : result?.error ? errorText(result.error) : null
          return (
            <Row key={model} title={
              <FormControlLabel sx={{ mr: 0 }} label={<Typography variant="body2">{model}</Typography>} control={
                <Checkbox size="small" checked={ticked.includes(model)}
                  onChange={(e) => setTicked(e.target.checked ? [...ticked, model] : ticked.filter((n) => n !== model))} />} />
            } detail={
              <Box component="span" role="status" sx={{ color: problem ? 'error.main' : result?.ok ? 'success.main' : undefined }}>
                {[model === defaultModel && t('aiServer.default'), problem || (result?.ok && t('aiServer.works'))].filter(Boolean).join(' · ')}
              </Box>
            }>
              <Button sx={{ color: 'primary.main' }} loading={result?.busy} onClick={() => test(model)} aria-label={t('aiServer.testModel', { model })}>{t('aiServer.test')}</Button>
            </Row>
          )
        })}
      </Rows>
      {found.length > SHOWN && <Typography variant="body2" color="textSecondary">{t('aiServer.more', { total: found.length - SHOWN })}</Typography>}
      {adding || noList ? (
        <Stack direction="row" spacing={1} component="form" onSubmit={(e) => { e.preventDefault(); add() }}>
          <TextField size="small" label={t('aiServer.modelName')} value={name} onChange={(e) => setName(e.target.value)} sx={{ flex: 1 }}
            slotProps={{ htmlInput: { maxLength: 200, autoCapitalize: 'none' } }} />
          <Button type="submit" variant="outlined" disabled={!name.trim()}>{t('common.add')}</Button>
        </Stack>
      ) : (
        <Stack direction="row" spacing={1}>
          <Button sx={{ color: 'primary.main' }} loading={list.isFetching} onClick={() => list.refetch()}>{t('aiServer.refresh')}</Button>
          <Button sx={{ color: 'primary.main' }} onClick={() => setAdding(true)}>{t('aiServer.addByName')}</Button>
        </Stack>
      )}
      <Button variant="contained" sx={primary} loading={busy} disabled={(!ticked.length && !optional) || ticked.length > MOST} onClick={() => onSave(ticked)}>
        {ticked.length || !optional ? saveLabel(ticked.length) : t('aiServer.allowAll')}
      </Button>
    </Stack>
  )
}
