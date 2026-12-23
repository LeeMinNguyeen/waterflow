import Alert from '@mui/material/Alert'
import Box from '@mui/material/Box'
import Button from '@mui/material/Button'
import { useTranslation } from 'react-i18next'

// A full load of the start page: what broke may be kept in the app's memory.
export function Crashed() {
  const { t } = useTranslation()
  return (
    <Box sx={{ p: 2 }}>
      <Alert
        severity="error"
        action={
          <Button color="inherit" size="small" href="/">
            {t('crashed.home')}
          </Button>
        }
      >
        {t('errors.unexpected_error')}
      </Alert>
    </Box>
  )
}
