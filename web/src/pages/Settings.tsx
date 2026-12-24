import ChevronLeftIcon from '@mui/icons-material/ChevronLeft'
import ChevronRightIcon from '@mui/icons-material/ChevronRight'
import Alert from '@mui/material/Alert'
import Box from '@mui/material/Box'
import Link from '@mui/material/Link'
import List from '@mui/material/List'
import ListItemButton from '@mui/material/ListItemButton'
import Stack from '@mui/material/Stack'
import Typography from '@mui/material/Typography'
import useMediaQuery from '@mui/material/useMediaQuery'
import { useTheme } from '@mui/material/styles'
import { Fragment, useId, type ReactNode } from 'react'
import { useTranslation } from 'react-i18next'
import { Link as RouterLink, Navigate, useParams } from 'react-router'
import { BookMembers } from '../components/BookMembers'
import { CalendarLink } from '../components/CalendarLink'
import { BookAssistant } from '../components/AssistantSwitch'
import { BookAiApps, ServerAiApps } from '../components/McpSwitches'
import { RefreshButton } from '../components/RefreshButton'
import type { Book } from '../lib/api'
import { useMcp } from '../lib/mcp'
import { useMe } from '../lib/queries'
import { Backups, Invites, Jobs, Restore, ServerSettings, Updates, Users } from './Admin'
import { AdminUsage } from './AdminUsage'
import { AiApps } from './AiApps'
import { BookGeneral } from './BookSettings'
import { Appearance, Devices, PrivacyOnServer, ProfileForm, Security, YourData } from './Profile'

type Item = { path: string; label: string; content: ReactNode; hidden?: boolean }
type Group = { title: string; items: Item[] }

// One menu for the user's, the open book's and the server's settings. Phones show the menu, then one page at a time;
// a desktop keeps the menu beside the page.
export function Settings({ book }: { book?: Book }) {
  const { t } = useTranslation()
  const theme = useTheme()
  const desktop = useMediaQuery(theme.breakpoints.up('md'))
  const { group, page } = useParams()
  const me = useMe()
  const aiApps = !!useMcp().data?.on
  if (!me.data) return null
  const { profile, id } = me.data
  const base = book ? `/books/${book.id}/settings` : '/settings'
  const groups: Group[] = [
    { title: t('settings.you'), items: [
      { path: 'you/profile', label: t('settings.profile'), content: <><ProfileForm profile={profile} /><Appearance /></> },
      { path: 'you/security', label: t('settings.security'), content: <><Security /><Devices profile={profile} /></> },
      { path: 'you/ai-apps', label: t('mcp.title'), content: <AiApps />, hidden: !aiApps },
      { path: 'you/data', label: t('settings.data'), content: <><PrivacyOnServer /><YourData profile={profile} /></> },
    ] },
    ...(book ? [{ title: book.name, items: [
      { path: 'book/general', label: t('settings.general'), content: <BookGeneral book={book} /> },
      { path: 'book/members', label: t('members.title'), content: <BookMembers book={book} /> },
      { path: 'book/calendar', label: t('settings.calendar'), content: <CalendarLink book={book} /> },
      ...(book.role === 'owner' ? [{ path: 'book/ai', label: t('settings.ai'), content: <><BookAssistant bookId={book.id} /><BookAiApps bookId={book.id} /></> }] : []),
    ] }] : []),
    ...(profile.is_admin ? [{ title: t('settings.server'), items: [
      { path: 'server/general', label: t('settings.general'), content: <><ServerSettings /><Updates /></> },
      { path: 'server/people', label: t('settings.people'), content: <><Invites /><Users selfId={id} /></> },
      { path: 'server/maintenance', label: t('settings.maintenance'),
        content: <><Jobs timezone={profile.timezone} /><Backups timezone={profile.timezone} /><Restore /></> },
      { path: 'server/ai', label: t('settings.ai'), content: <ServerAiApps /> },
      { path: 'server/usage', label: t('settings.usage'), content: <AdminUsage /> },
    ] }] : []),
  ]
  const open = group ? groups.find((g) => g.items.some((i) => i.path === `${group}/${page}`)) : undefined
  const item = open?.items.find((i) => i.path === `${group}/${page}`)

  if (group === 'server' && !profile.is_admin) return <Alert severity="info">{t('errors.admin_only')}</Alert>
  if (group && !item) return <Navigate to={base} replace />
  if (desktop && !item) return <Navigate to={`${base}/you/profile`} replace />

  const title = (variant: 'h1' | 'h2') => item && (
    <Stack direction="row" spacing={0.5} sx={{ alignItems: 'center', minHeight: 36 }}>
      <Typography variant={variant} component={desktop ? 'h2' : 'h1'}>{item.label}</Typography>
      {book && group === 'book' && <RefreshButton bookId={book.id} />}
    </Stack>
  )

  if (!desktop) {
    if (!item) {
      return (
        <Stack spacing={2}>
          <Typography variant="h1">{t('settings.title')}</Typography>
          <Menu groups={groups} base={base} />
        </Stack>
      )
    }
    return (
      <Stack spacing={2}>
        <Box>
          <Link component={RouterLink} to={base} variant="body2" color="textSecondary" underline="hover"
            sx={{ display: 'inline-flex', alignItems: 'center', minHeight: 36, ml: -0.5 }}>
            <ChevronLeftIcon fontSize="small" />{group === 'you' ? t('settings.title') : `${t('settings.title')} / ${open!.title}`}
          </Link>
          {title('h1')}
        </Box>
        {item.content}
      </Stack>
    )
  }
  return (
    <Stack spacing={2.5}>
      <Typography variant="h1">{t('settings.title')}</Typography>
      <Box sx={{ display: 'flex', alignItems: 'flex-start', gap: 6 }}>
        <Box component="nav" aria-label={t('settings.title')} sx={{ width: 190, flexShrink: 0, ml: -1.25 }}>
          <Menu groups={groups} base={base} current={item!.path} />
        </Box>
        <Stack spacing={2} sx={{ flex: 1, minWidth: 0, maxWidth: group === 'server' ? 800 : 680 }}>
          {title('h2')}
          {item!.content}
        </Stack>
      </Box>
    </Stack>
  )
}

// With `current` it's the desktop's column beside the page, without it the phone's full-width rows.
function Menu({ groups, base, current }: { groups: Group[]; base: string; current?: string }) {
  const id = useId()
  return (
    <Stack spacing={2}>
      {groups.map((g, n) => (
        <Fragment key={n}>
          <Box>
            <Typography id={`${id}-${n}`} variant="body2" color="textSecondary" noWrap sx={{ px: current ? 1.25 : 0, mb: 0.5 }}>{g.title}</Typography>
            <List aria-labelledby={`${id}-${n}`} disablePadding>
              {g.items.filter((i) => !i.hidden).map((i) => (
                <ListItemButton key={i.path} component={RouterLink} to={`${base}/${i.path}`} selected={i.path === current}
                  sx={current
                    ? { minHeight: 36, py: 0, px: 1.25, borderRadius: '7px', color: 'text.secondary',
                        '&.Mui-selected, &.Mui-selected:hover': { bgcolor: 'action.hover', color: 'text.primary', fontWeight: 500 } }
                    : { minHeight: 45, py: 0, px: 0, justifyContent: 'space-between', borderBottom: 1, borderColor: 'divider' }}>
                  {i.label}
                  {!current && <ChevronRightIcon fontSize="small" sx={{ color: 'text.disabled' }} />}
                </ListItemButton>
              ))}
            </List>
          </Box>
        </Fragment>
      ))}
    </Stack>
  )
}
