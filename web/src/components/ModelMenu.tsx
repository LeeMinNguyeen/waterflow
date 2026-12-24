import ArrowDropDownIcon from '@mui/icons-material/ArrowDropDown'
import Button from '@mui/material/Button'
import Divider from '@mui/material/Divider'
import ListSubheader from '@mui/material/ListSubheader'
import Menu from '@mui/material/Menu'
import MenuItem from '@mui/material/MenuItem'
import Typography from '@mui/material/Typography'
import { useState } from 'react'
import { useTranslation } from 'react-i18next'
import { Link as RouterLink } from 'react-router'
import { sameChoice } from '../lib/ai'
import type { AssistantModel } from '../lib/api'

type Props = {
  models: AssistantModel[]
  value: AssistantModel
  fallback: AssistantModel | null
  limit: number
  keysTo: string
  onPick: (model: AssistantModel) => void
}

export function ModelMenu({ models, value, fallback, limit, keysTo, onPick }: Props) {
  const { t } = useTranslation()
  const [anchor, setAnchor] = useState<HTMLElement | null>(null)
  const groups = [...new Set(models.map((m) => `${m.provider_id} ${m.own_key}`))]
    .map((group) => models.filter((m) => `${m.provider_id} ${m.own_key}` === group))
  return (
    <>
      <Button size="small" color="inherit" endIcon={<ArrowDropDownIcon />} aria-haspopup="menu" aria-label={t('assistant.model', { model: value.model })}
        sx={{ color: 'text.secondary', fontWeight: 400, minWidth: 0, textTransform: 'none' }} onClick={(e) => setAnchor(e.currentTarget)}>
        <Typography variant="caption" noWrap>{value.model}</Typography>
      </Button>
      <Menu anchorEl={anchor} open={!!anchor} onClose={() => setAnchor(null)} anchorOrigin={{ vertical: 'top', horizontal: 'left' }}
        transformOrigin={{ vertical: 'bottom', horizontal: 'left' }} slotProps={{ paper: { sx: { maxHeight: '60dvh', minWidth: 240 } } }}>
        {groups.flatMap((group) => {
          const { provider_id, provider, own_key } = group[0]
          return [
            <ListSubheader key={`${provider_id} ${own_key}`}>{provider} · {t(own_key ? 'assistant.yourKey' : 'assistant.serverKey')}</ListSubheader>,
            ...group.map((m) => (
              <MenuItem key={`${provider_id} ${own_key} ${m.model}`} role="menuitemradio" aria-checked={sameChoice(m, value)} selected={sameChoice(m, value)}
                sx={{ justifyContent: 'space-between', gap: 2 }} onClick={() => { setAnchor(null); onPick(m) }}>
                {m.model}
                {sameChoice(m, fallback) && <Typography variant="caption" color="textSecondary">{t('aiServer.default')}</Typography>}
              </MenuItem>
            )),
            ...(own_key ? [<Typography key={`${provider_id} free`} component="li" variant="caption" color="textSecondary" sx={{ display: 'block', px: 2, pb: 0.5 }}>
              {t('assistant.free', { limit })}
            </Typography>] : []),
          ]
        })}
        <Divider />
        <MenuItem component={RouterLink} to={keysTo}>{t('assistant.yourKeys')}</MenuItem>
      </Menu>
    </>
  )
}
