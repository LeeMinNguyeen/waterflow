import CheckIcon from '@mui/icons-material/Check'
import CloseIcon from '@mui/icons-material/Close'
import Box from '@mui/material/Box'
import Checkbox from '@mui/material/Checkbox'
import FormControlLabel from '@mui/material/FormControlLabel'
import Link from '@mui/material/Link'
import Stack from '@mui/material/Stack'
import Typography from '@mui/material/Typography'
import { useTranslation } from 'react-i18next'
import type { McpBook } from '../lib/api'

export function McpAbilities() {
  const { t } = useTranslation()
  return (
    <Stack spacing={1.5}>
      <Stack direction="row" spacing={1.5}><CheckIcon fontSize="small" color="success" /><Typography variant="body2">{t('mcp.reads')}</Typography></Stack>
      <Stack direction="row" spacing={1.5}><CloseIcon fontSize="small" color="disabled" /><Typography variant="body2">{t('mcp.cannot')}</Typography></Stack>
    </Stack>
  )
}

export function McpBookChecks({ books, chosen, onChange }: { books: McpBook[]; chosen: string[]; onChange: (ids: string[]) => void }) {
  const { t } = useTranslation()
  return (
    <Box component="fieldset" sx={{ border: 0, m: 0, p: 0, minWidth: 0 }}>
      <Typography component="legend" variant="h2" sx={{ p: 0 }}>{t('mcp.books')}</Typography>
      {books.map((b) => (
        <FormControlLabel key={b.id} disabled={!b.allowed}
          sx={{ display: 'flex', m: 0, gap: 1, minHeight: 56, borderBottom: 1, borderColor: 'divider' }}
          control={<Checkbox checked={chosen.includes(b.id)}
            onChange={(e) => onChange(e.target.checked ? [...chosen, b.id] : chosen.filter((id) => id !== b.id))} />}
          label={
            <>
              <Typography variant="body2" color={b.allowed ? 'textPrimary' : 'textSecondary'}>{b.name}</Typography>
              <Typography variant="body2" color="textSecondary" sx={{ fontSize: 13 }}>
                {!b.allowed && b.role === 'owner'
                  ? <>{t('mcp.offOwn')} <Link href={`/books/${b.id}/settings/book/ai`} target="_blank">{t('mcp.turnOn')}</Link></>
                  : t(!b.allowed ? 'mcp.notAllowed' : b.shared ? 'mcp.shared' : 'mcp.onlyYou')}
              </Typography>
            </>
          } />
      ))}
    </Box>
  )
}
