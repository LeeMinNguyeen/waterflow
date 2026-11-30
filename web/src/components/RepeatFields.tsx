import Box from '@mui/material/Box'
import MenuItem from '@mui/material/MenuItem'
import Stack from '@mui/material/Stack'
import TextField from '@mui/material/TextField'
import { useTranslation } from 'react-i18next'
import { recurringUnits, type RecurringMode } from '../lib/api'
import { repeatChoices, type RepeatChoice, type RepeatForm } from '../lib/repeat'
import { DateField } from './DateField'
import { Pill } from './PhoneForm'

const MODES: RecurringMode[] = ['auto', 'remind']

export function RepeatFields({ value, onChange, onInvalid, phone, disabled = false }: {
  value: RepeatForm; onChange: (patch: Partial<RepeatForm>) => void; onInvalid: (invalid: boolean) => void; phone: boolean; disabled?: boolean
}) {
  const { t } = useTranslation()
  const choiceName = (c: RepeatChoice) => t(c === 'never' ? 'txn.repeatNever' : c === 'custom' ? 'txn.repeatCustom' : `recurring.every.${c}`)
  const every = /^\d+$/.test(value.every) ? Number(value.every) : 0
  const unitName = (u: (typeof recurringUnits)[number]) => t(`recurring.unit_${u}`, { count: every || 1 })
  const repeating = value.choice !== 'never'
  const everyField = (
    <TextField disabled={disabled} label={t('recurring.everyLabel')} value={value.every} onChange={(e) => onChange({ every: e.target.value.replace(/\D/g, '').slice(0, 3) })}
      error={!!value.every && !(every >= 1 && every <= 366)} slotProps={{ htmlInput: { inputMode: 'numeric' } }} sx={{ width: 110 }} />
  )
  if (phone) {
    const pills = <T extends string>(items: T[], current: T, label: (i: T) => string, pick: (i: T) => void) => (
      <Box sx={{ display: 'flex', flexWrap: 'wrap', gap: 1 }}>
        {items.map((i) => <Pill key={i} look="outlined" selected={i === current} aria-pressed={i === current} disabled={disabled} onClick={() => pick(i)}>{label(i)}</Pill>)}
      </Box>
    )
    return (
      <Stack spacing={2.5}>
        {pills(repeatChoices, value.choice, choiceName, (choice) => onChange({ choice }))}
        {value.choice === 'custom' && (
          <Stack spacing={1.5}>
            {everyField}
            {pills([...recurringUnits], value.unit, unitName, (unit) => onChange({ unit }))}
          </Stack>
        )}
        {repeating && pills(MODES, value.mode, (m) => t(`recurring.modeOptions.${m}`), (mode) => onChange({ mode }))}
        {repeating && <DateField onInvalid={onInvalid} disabled={disabled} label={t('recurring.endsOn')} value={value.endsOn} onChange={(endsOn) => onChange({ endsOn })} />}
      </Stack>
    )
  }
  return (
    <Stack spacing={2}>
      <TextField select disabled={disabled} label={t('txn.repeat')} value={value.choice} onChange={(e) => onChange({ choice: e.target.value as RepeatChoice })}>
        {repeatChoices.map((c) => <MenuItem key={c} value={c}>{choiceName(c)}</MenuItem>)}
      </TextField>
      {value.choice === 'custom' && (
        <Stack direction="row" spacing={2}>
          {everyField}
          <TextField select disabled={disabled} label={t('recurring.unitLabel')} value={value.unit} onChange={(e) => onChange({ unit: e.target.value as typeof value.unit })} sx={{ flex: 1 }}>
            {recurringUnits.map((u) => <MenuItem key={u} value={u}>{unitName(u)}</MenuItem>)}
          </TextField>
        </Stack>
      )}
      {repeating && (
        <Box sx={{ display: 'grid', gap: 2, gridTemplateColumns: '1fr 1fr' }}>
          <TextField select disabled={disabled} label={t('recurring.modeLabel')} value={value.mode} onChange={(e) => onChange({ mode: e.target.value as RecurringMode })}>
            {MODES.map((m) => <MenuItem key={m} value={m}>{t(`recurring.modeOptions.${m}`)}</MenuItem>)}
          </TextField>
          <DateField onInvalid={onInvalid} disabled={disabled} label={t('recurring.endsOn')} value={value.endsOn} onChange={(endsOn) => onChange({ endsOn })} />
        </Box>
      )}
    </Stack>
  )
}
