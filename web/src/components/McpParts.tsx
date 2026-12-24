import CheckIcon from '@mui/icons-material/Check'
import CloseIcon from '@mui/icons-material/Close'
import Box from '@mui/material/Box'
import Checkbox from '@mui/material/Checkbox'
import FormControlLabel from '@mui/material/FormControlLabel'
import Link from '@mui/material/Link'
import Radio from '@mui/material/Radio'
import RadioGroup from '@mui/material/RadioGroup'
import Stack from '@mui/material/Stack'
import Typography from '@mui/material/Typography'
import { useId, type ReactNode } from 'react'
import { useTranslation } from 'react-i18next'
import type { McpBook } from '../lib/api'
import { access, mayPrepare, type McpAccess } from '../lib/mcp'

// read: reads only. prepare: also drafts. either: the person hasn't chosen yet.
export function McpAbilities({ may = 'either' }: { may?: 'read' | 'prepare' | 'either' }) {
  const { t } = useTranslation()
  const line = (icon: ReactNode, text: string) => (
    <Stack direction="row" spacing={1.5}>{icon}<Typography variant="body2">{text}</Typography></Stack>
  )
  const yes = <CheckIcon fontSize="small" color="success" />
  return (
    <Stack spacing={1.5}>
      {line(yes, t('mcp.reads'))}
      {may !== 'read' && line(yes, t(may === 'prepare' ? 'mcp.prepares' : 'mcp.preparesIf'))}
      {line(<CloseIcon fontSize="small" color="disabled" />, t(may === 'read' ? 'mcp.cannot' : 'mcp.cannotSave'))}
    </Stack>
  )
}

const row = { display: 'flex', m: 0, gap: 1, minHeight: 56 }

function Label({ title, hint, hintId, muted }: { title: string; hint?: ReactNode; hintId?: string; muted?: boolean }) {
  return (
    <>
      <Typography variant="body2" color={muted ? 'textSecondary' : 'textPrimary'}>{title}</Typography>
      {hint && <Typography id={hintId} variant="body2" color="textSecondary" sx={{ fontSize: 13 }}>{hint}</Typography>}
    </>
  )
}

export function McpChoices({ books, value, onChange }: { books: McpBook[]; value: McpAccess; onChange: (a: McpAccess) => void }) {
  const { t } = useTranslation()
  const id = useId()
  const chosen = access(books, value)
  const without = (ids: string[], id: string, keep: boolean) => keep ? [...ids, id] : ids.filter((i) => i !== id)
  const turnOn = (b: McpBook) => <Link href={`/books/${b.id}/settings/book/ai`} target="_blank">{t('mcp.turnOn')}</Link>
  return (
    <>
      <Box component="fieldset" sx={{ border: 0, m: 0, p: 0, minWidth: 0 }}>
        <Typography component="legend" variant="h2" sx={{ p: 0 }}>{t('mcp.may')}</Typography>
        <RadioGroup value={value.prepare ? 'prepare' : 'read'} onChange={(e) => onChange({ ...value, prepare: e.target.value === 'prepare' })}>
          <FormControlLabel value="read" sx={row} control={<Radio />} label={<Label title={t('mcp.readOnly')} hint={t('mcp.readOnlyHint')} />} />
          <FormControlLabel value="prepare" sx={row} control={<Radio />} label={<Label title={t('mcp.readPrepare')} hint={t('mcp.readPrepareHint')} />} />
        </RadioGroup>
      </Box>
      <Box component="fieldset" sx={{ border: 0, m: 0, p: 0, minWidth: 0 }}>
        <Typography component="legend" variant="h2" sx={{ p: 0 }}>{t('mcp.books')}</Typography>
        {books.map((b) => (
          <Box key={b.id} sx={{ borderBottom: 1, borderColor: 'divider' }}>
            <FormControlLabel disabled={!b.allowed} sx={row}
              control={<Checkbox checked={chosen.books.includes(b.id)}
                onChange={(e) => onChange({ ...value, books: without(value.books, b.id, e.target.checked) })} />}
              label={<Label title={b.name} muted={!b.allowed} hint={!b.allowed && b.role === 'owner'
                ? <>{t('mcp.offOwn')} {turnOn(b)}</> : t(!b.allowed ? 'mcp.notAllowed' : b.shared ? 'mcp.shared' : 'mcp.onlyYou')} />} />
            {value.prepare && chosen.books.includes(b.id) && (
              <FormControlLabel disabled={!mayPrepare(b)} sx={{ ...row, ml: 4 }}
                control={<Checkbox checked={chosen.write.includes(b.id)} slotProps={{ input: { 'aria-label': `${t('mcp.mayPrepare')}: ${b.name}`, 'aria-describedby': `${id}-${b.id}` } }}
                  onChange={(e) => onChange({ ...value, not: without(value.not, b.id, !e.target.checked) })} />}
                label={<Label hintId={`${id}-${b.id}`} title={t('mcp.mayPrepare')} muted={!mayPrepare(b)} hint={b.role === 'viewer' ? t('mcp.viewOnly')
                  : b.changes ? null : b.role === 'owner' ? <>{t('mcp.changesOffOwn')} {turnOn(b)}</> : t('mcp.changesOff')} />} />
            )}
          </Box>
        ))}
      </Box>
    </>
  )
}
