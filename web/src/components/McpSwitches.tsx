import Alert from '@mui/material/Alert'
import Button from '@mui/material/Button'
import Checkbox from '@mui/material/Checkbox'
import FormControlLabel from '@mui/material/FormControlLabel'
import Stack from '@mui/material/Stack'
import Switch from '@mui/material/Switch'
import Typography from '@mui/material/Typography'
import { useQueryClient } from '@tanstack/react-query'
import { useState } from 'react'
import { useTranslation } from 'react-i18next'
import { send } from '../lib/api'
import { mcpKey, useMcp } from '../lib/mcp'
import { useErrorText } from './errors'
import { FormSection } from './Page'

export function SwitchRow({ label, hint, checked, disabled, onChange }: { label: string; hint: string; checked: boolean; disabled?: boolean; onChange: (on: boolean) => void }) {
  return (
    <FormControlLabel disabled={disabled} sx={{ alignItems: 'flex-start', m: 0, gap: 1.5 }}
      control={<Switch checked={checked} onChange={(e) => onChange(e.target.checked)} />}
      label={
        <>
          <Typography variant="body2">{label}</Typography>
          <Typography variant="body2" color="textSecondary" sx={{ fontSize: 13 }}>{hint}</Typography>
        </>
      } />
  )
}

function useSave() {
  const qc = useQueryClient()
  const [state, setState] = useState<{ error?: unknown; busy?: boolean }>({})
  async function save(path: string, body: unknown) {
    setState({ busy: true })
    try {
      await send('PUT', path, body)
      await qc.invalidateQueries({ queryKey: mcpKey })
      setState({})
    } catch (error) {
      setState({ error })
    }
  }
  return { ...state, save }
}

export function ServerAiApps() {
  const { t } = useTranslation()
  const errorText = useErrorText()
  const mcp = useMcp()
  const { save, busy, error } = useSave()
  if (!mcp.data) return null
  return (
    <FormSection title={t('mcp.title')}>
      <SwitchRow label={t('mcp.serverSwitch')} hint={t('mcp.serverHint')} checked={mcp.data.on} disabled={busy}
        onChange={(on) => save('/v1/admin/mcp', { on })} />
      {error ? <Alert severity="error">{errorText(error)}</Alert> : null}
      <Typography variant="caption" color="textSecondary">{t('mcp.serverNote')}</Typography>
    </FormSection>
  )
}

// For a book's owner, and only while the server's switch is on.
export function BookAiApps({ bookId }: { bookId: string }) {
  const { t } = useTranslation()
  const errorText = useErrorText()
  const mcp = useMcp()
  const { save, busy, error } = useSave()
  const [understood, setUnderstood] = useState(false)
  const book = mcp.data?.books.find((b) => b.id === bookId)
  if (!mcp.data?.on || !book) return null
  return (
    <FormSection title={t('mcp.title')}>
      {!book.allowed && (
        <FormControlLabel control={<Checkbox checked={understood} onChange={(e) => setUnderstood(e.target.checked)} />}
          label={<Typography variant="body2">{t('mcp.bookConfirm')}</Typography>} />
      )}
      <SwitchRow label={t('mcp.bookSwitch')} hint={t('mcp.bookHint')} checked={book.allowed} disabled={busy || (!book.allowed && !understood)}
        onChange={(on) => { setUnderstood(false); void save(`/v1/books/${bookId}/mcp`, { on, confirm: on }) }} />
      {error ? <Alert severity="error">{errorText(error)}</Alert> : null}
      <Typography variant="caption" color="textSecondary">{t('mcp.bookNote')}</Typography>
      {book.allowed && <Changes bookId={bookId} on={book.changes} />}
    </FormSection>
  )
}

function Changes({ bookId, on }: { bookId: string; on: boolean }) {
  const { t } = useTranslation()
  const errorText = useErrorText()
  const { save, busy, error } = useSave()
  const [asking, setAsking] = useState(false)
  const [understood, setUnderstood] = useState(false)
  const set = (next: boolean) => {
    setAsking(false)
    void save(`/v1/books/${bookId}/mcp-changes`, { on: next, confirm: next })
  }
  return (
    <Stack spacing={1.5}>
      <SwitchRow label={t('mcp.changesSwitch')} hint={t('mcp.changesHint')} checked={on} disabled={busy}
        onChange={(next) => { setUnderstood(false); if (next) setAsking(true); else set(false) }} />
      {asking && !on && (
        <Stack spacing={1} sx={{ border: 1, borderColor: 'divider', borderRadius: 2, p: 1.5 }}>
          <Typography variant="body2" sx={{ fontWeight: 600 }}>{t('mcp.changesBefore')}</Typography>
          <Typography variant="body2" color="textSecondary">{t('mcp.changesWarning')}</Typography>
          <FormControlLabel control={<Checkbox checked={understood} onChange={(e) => setUnderstood(e.target.checked)} />}
            label={<Typography variant="body2">{t('mcp.changesConfirm')}</Typography>} />
          <Stack direction="row" spacing={1}>
            <Button variant="contained" loading={busy} disabled={!understood} onClick={() => set(true)}>{t('mcp.changesAllow')}</Button>
            <Button onClick={() => setAsking(false)}>{t('common.cancel')}</Button>
          </Stack>
        </Stack>
      )}
      {error ? <Alert severity="error">{errorText(error)}</Alert> : null}
      <Typography variant="caption" color="textSecondary">{t('mcp.changesNote')}</Typography>
    </Stack>
  )
}
