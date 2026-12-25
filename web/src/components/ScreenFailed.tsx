import Alert from '@mui/material/Alert'
import Button from '@mui/material/Button'
import { Component, type ReactNode } from 'react'
import { useTranslation } from 'react-i18next'

function Failed() {
  const { t } = useTranslation()
  const reload = <Button color="inherit" size="small" onClick={() => window.location.reload()}>{t('admin.reload')}</Button>
  return <Alert severity="error" action={reload} sx={{ m: 2 }}>{t('errors.unexpected_error')}</Alert>
}

export class ScreenFailed extends Component<{ children: ReactNode }, { failed: boolean }> {
  state = { failed: false }

  static getDerivedStateFromError() {
    return { failed: true }
  }

  render() {
    return this.state.failed ? <Failed /> : this.props.children
  }
}
