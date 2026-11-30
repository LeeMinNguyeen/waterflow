import Checkbox from '@mui/material/Checkbox'
import FormControlLabel from '@mui/material/FormControlLabel'
import Stack from '@mui/material/Stack'
import Typography from '@mui/material/Typography'
import { useTranslation } from 'react-i18next'
import { monthName } from '../lib/countedOn'

type Props = { checked: boolean; countsOn?: string; hint?: string; onChange: (checked: boolean) => void }

export function CountNextMonthField({ checked, countsOn = '', hint, onChange }: Props) {
  const { t } = useTranslation()
  return (
    <Stack>
      <FormControlLabel label={t('txn.countNextMonth')} sx={{ ml: 0 }}
        control={<Checkbox checked={checked} onChange={(e) => onChange(e.target.checked)} />} />
      {checked && (
        <Typography variant="body2" color="textSecondary" sx={{ pl: '42px' }}>
          {hint ?? t('txn.countsIn', { month: monthName(countsOn) })}
        </Typography>
      )}
    </Stack>
  )
}
