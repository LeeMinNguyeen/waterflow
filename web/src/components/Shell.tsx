import AccountBalanceWalletIcon from '@mui/icons-material/AccountBalanceWallet'
import AddIcon from '@mui/icons-material/Add'
import AssistantIcon from '@mui/icons-material/AutoAwesomeOutlined'
import AdminPanelSettingsIcon from '@mui/icons-material/AdminPanelSettings'
import CheckIcon from '@mui/icons-material/Check'
import ExpandMoreIcon from '@mui/icons-material/ExpandMore'
import MoreHorizIcon from '@mui/icons-material/MoreHoriz'
import CategoryIcon from '@mui/icons-material/CategoryOutlined'
import DashboardIcon from '@mui/icons-material/SpaceDashboardOutlined'
import ReceiptLongIcon from '@mui/icons-material/ReceiptLong'
import LogoutIcon from '@mui/icons-material/Logout'
import RecurringIcon from '@mui/icons-material/EventRepeatOutlined'
import PeopleIcon from '@mui/icons-material/PeopleOutlined'
import PersonIcon from '@mui/icons-material/PersonOutlined'
import SettingsIcon from '@mui/icons-material/Settings'
import VisibilityIcon from '@mui/icons-material/VisibilityOutlined'
import VisibilityOffIcon from '@mui/icons-material/VisibilityOffOutlined'
import AppBar from '@mui/material/AppBar'
import BottomNavigation from '@mui/material/BottomNavigation'
import BottomNavigationAction from '@mui/material/BottomNavigationAction'
import Box from '@mui/material/Box'
import Divider from '@mui/material/Divider'
import Button from '@mui/material/Button'
import Drawer from '@mui/material/Drawer'
import Fab from '@mui/material/Fab'
import IconButton from '@mui/material/IconButton'
import List from '@mui/material/List'
import ListItemButton from '@mui/material/ListItemButton'
import ListItemIcon from '@mui/material/ListItemIcon'
import ListItemText from '@mui/material/ListItemText'
import ListSubheader from '@mui/material/ListSubheader'
import MenuItem from '@mui/material/MenuItem'
import Paper from '@mui/material/Paper'
import Select from '@mui/material/Select'
import Toolbar from '@mui/material/Toolbar'
import Tooltip from '@mui/material/Tooltip'
import Typography from '@mui/material/Typography'
import useMediaQuery from '@mui/material/useMediaQuery'
import { useTheme } from '@mui/material/styles'
import { useEffect, useState, type ReactNode } from 'react'
import { useTranslation } from 'react-i18next'
import { useHideAmounts } from '../lib/hideAmounts'
import { Link as RouterLink, useLocation, useNavigate } from 'react-router'
import type { Book, Transaction } from '../lib/api'
import { useReportUse } from '../lib/useReportUse'
import { useBookChanges, useBooks, useInstance, useMe } from '../lib/queries'
import { signOut } from '../auth/signOut'
import { BookInvites } from './BookInvites'
import { UpdatingNotice } from './UpdatingNotice'
import { TxnContext } from './txnContext'
import { TxnDialog, type TxnDefaults } from './TxnDialog'

const SIDEBAR = 224

function BookSwitcher({ book }: { book: Book }) {
  const { t } = useTranslation()
  const navigate = useNavigate()
  const books = useBooks()
  const open = (books.data ?? []).filter((b) => !b.archived_at || b.id === book.id)
  return (
    <Select
      size="small"
      fullWidth
      sx={{ fontWeight: 500 }}
      value={book.id}
      aria-label={t('book.switch')}
      onChange={(e) => (e.target.value === 'new' ? navigate('/books/new', { state: { fromApp: true } }) : navigate(`/books/${e.target.value}`))}
    >
      {open.map((b) => (
        <MenuItem key={b.id} value={b.id}>
          {b.name}
        </MenuItem>
      ))}
      <Divider />
      <MenuItem value="new">
        <ListItemIcon>
          <AddIcon fontSize="small" />
        </ListItemIcon>
        {t('book.new')}
      </MenuItem>
    </Select>
  )
}

// Desktop first: a fixed sidebar with the book switcher and the book's pages.
// Phones get the book's name on top and the pages in a bar at the bottom until
// the mobile app is in the stores (main.tsx sends phones there then).
export function Shell({ book, children }: { book: Book; children: ReactNode }) {
  useBookChanges(book.id)
  const [dialog, setDialog] = useState<{ txn: Transaction | null; defaults?: TxnDefaults } | null>(null)
  const openTxn = (txn: Transaction | null, defaults?: TxnDefaults) => setDialog({ txn, defaults })
  return (
    <TxnContext.Provider value={openTxn}>
      <Frame book={book} onAdd={() => openTxn(null)}>
        {children}
      </Frame>
      {dialog && (
        <TxnDialog key={dialog.txn?.id ?? 'new'} book={book} txn={dialog.txn} defaults={dialog.defaults} onClose={() => setDialog(null)} />
      )}
    </TxnContext.Provider>
  )
}

function Frame({ book, children, onAdd }: { book: Book; children: ReactNode; onAdd: () => void }) {
  const { t } = useTranslation()
  const theme = useTheme()
  const desktop = useMediaQuery(theme.breakpoints.up('md'))
  const dark = theme.palette.mode === 'dark'
  const { hidden } = useHideAmounts()
  const reportUse = useReportUse()
  useEffect(() => reportUse(desktop ? 'layout_desktop' : 'layout_phone'), [reportUse, desktop])
  useEffect(() => reportUse(dark ? 'appearance_dark' : 'appearance_light'), [reportUse, dark])
  useEffect(() => { if (hidden) reportUse('hide_amounts') }, [reportUse, hidden])
  const { pathname } = useLocation()
  const me = useMe()
  const version = useInstance().data?.server_version
  const canAdd = book.role !== 'viewer'
  const pages = [
    { to: `/books/${book.id}`, label: t('nav.dashboard'), icon: <DashboardIcon /> },
    { to: `/books/${book.id}/transactions`, label: t('nav.transactions'), icon: <ReceiptLongIcon /> },
    { to: `/books/${book.id}/recurring`, label: t('nav.recurring'), icon: <RecurringIcon />, phoneMore: true },
    { to: `/books/${book.id}/accounts`, label: t('accounts.title'), icon: <AccountBalanceWalletIcon /> },
    { to: `/books/${book.id}/people`, label: t('nav.people'), icon: <PeopleIcon />, phoneMore: true },
    { to: `/books/${book.id}/categories`, label: t('nav.categories'), icon: <CategoryIcon /> },
    { to: `/books/${book.id}/assistant`, label: t('nav.assistant'), icon: <AssistantIcon />, phoneMore: true },
    { to: `/books/${book.id}/settings`, label: t('book.settings'), icon: <SettingsIcon /> },
    ...(me.data?.profile.is_admin ? [{ to: `/books/${book.id}/admin`, label: t('nav.admin'), icon: <AdminPanelSettingsIcon /> }] : []),
  ]

  if (!desktop) {
    return (
      <PhoneFrame book={book} pages={pages} canAdd={canAdd} onAdd={onAdd} admin={!!me.data?.profile.is_admin}>
        {children}
      </PhoneFrame>
    )
  }

  return (
    <Box sx={{ display: 'flex', minHeight: '100dvh' }}>
      <Drawer
        variant="permanent"
        sx={{ width: SIDEBAR, flexShrink: 0, '& .MuiDrawer-paper': { width: SIDEBAR, boxSizing: 'border-box', bgcolor: 'background.sidebar',
          borderColor: 'divider', px: 1.5, pt: 2.5, pb: 2 } }}
      >
        <Box sx={{ display: 'flex', alignItems: 'center', px: 1, mb: 2.5 }}>
          <Typography sx={{ fontWeight: 600, fontSize: 15, letterSpacing: '-0.01em', flex: 1 }}>
            {t('app.name')}
            {version && (
              <Typography component="span" variant="caption" color="textDisabled" title={t('admin.version', { version })} sx={{ ml: 0.75 }}>
                {/^\d/.test(version) ? `v${version}` : version}
              </Typography>
            )}
          </Typography>
          <HideAmountsButton size="small" />
        </Box>
        <BookSwitcher book={book} />
        {canAdd && (
          <Button variant="contained" fullWidth startIcon={<AddIcon />} onClick={onAdd} sx={{ mt: 1.5 }}>
            {t('txn.add')}
          </Button>
        )}
        <List sx={{ mt: 2.5, py: 0, display: 'flex', flexDirection: 'column', gap: 0.25 }}>
          {pages.map((p) => (
            <ListItemButton key={p.to} component={RouterLink} to={p.to} selected={pathname === p.to}
              sx={(theme) => ({ minHeight: 34, py: 0, px: 1.25, borderRadius: '7px', color: 'text.secondary',
                '&:hover': { bgcolor: theme.palette.divider },
                '&.Mui-selected, &.Mui-selected:hover': { bgcolor: theme.palette.divider, color: 'text.primary', fontWeight: 500 } })}>
              <ListItemIcon sx={{ minWidth: 0, mr: 1.5, color: 'inherit', '& svg': { fontSize: 20 } }}>{p.icon}</ListItemIcon>
              {p.label}
            </ListItemButton>
          ))}
        </List>
        <Box sx={{ flex: 1 }} />
        <Box sx={{ borderTop: 1, borderColor: 'divider', pt: 1.5, display: 'flex', alignItems: 'center', gap: 1 }}>
          <ListItemButton component={RouterLink} to={`/books/${book.id}/profile`} selected={pathname.endsWith('/profile')}
            sx={(theme) => ({ borderRadius: '7px', px: 1.25, minHeight: 34, py: 0, flex: 1, minWidth: 0, color: 'text.secondary', fontSize: 13,
              '&.Mui-selected, &.Mui-selected:hover': { bgcolor: theme.palette.divider, color: 'text.primary' } })}>
            <Box component="span" sx={{ overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>{me.data?.profile.username}</Box>
          </ListItemButton>
          <Tooltip title={t('auth.signOut')}>
            <IconButton size="small" onClick={() => signOut()} aria-label={t('auth.signOut')}>
              <LogoutIcon fontSize="small" />
            </IconButton>
          </Tooltip>
        </Box>
      </Drawer>
      <Box component="main" sx={{ flex: 1, minWidth: 0, px: 6, pt: 4.5, pb: 7 }}>
        <UpdatingNotice />
        <BookInvites />
        {children}
      </Box>
    </Box>
  )
}

type Page = { to: string; label: string; icon: ReactNode; phoneMore?: boolean }
const NAV_HEIGHT = 64

// Phones: the book's name on top opens a list of books; the main pages sit in
// a bar at the bottom, within reach of a thumb, with the rest under More.
function PhoneFrame({ book, pages, canAdd, onAdd, admin, children }: {
  book: Book; pages: Page[]; canAdd: boolean; onAdd: () => void; admin: boolean; children: ReactNode
}) {
  const { t } = useTranslation()
  const navigate = useNavigate()
  const { pathname } = useLocation()
  const books = useBooks()
  const [sheet, setSheet] = useState<'books' | 'more' | null>(null)
  const main = pages.filter((p) => !p.phoneMore).slice(0, 4) // dashboard, transactions, accounts, categories
  const more: Page[] = [
    ...pages.filter((p) => p.phoneMore),
    { to: `/books/${book.id}/settings`, label: t('book.settings'), icon: <SettingsIcon /> },
    ...(admin ? [{ to: `/books/${book.id}/admin`, label: t('nav.admin'), icon: <AdminPanelSettingsIcon /> }] : []),
    { to: `/books/${book.id}/profile`, label: t('nav.profile'), icon: <PersonIcon /> },
  ]
  const current = main.some((p) => p.to === pathname) ? pathname : 'more'
  const go = (to: string, state?: unknown) => {
    setSheet(null)
    navigate(to, { state })
  }
  const open = (books.data ?? []).filter((b) => !b.archived_at || b.id === book.id)
  const bottom = `calc(${NAV_HEIGHT}px + env(safe-area-inset-bottom))`

  return (
    <Box sx={{ minHeight: '100dvh' }}>
      <AppBar position="sticky" elevation={0} sx={{ bgcolor: 'background.default', color: 'text.primary', borderBottom: 1, borderColor: 'divider' }}>
        <Toolbar>
          <Button color="inherit" onClick={() => setSheet('books')} endIcon={<ExpandMoreIcon />} aria-label={t('book.switch')}
            sx={{ fontSize: 17, fontWeight: 600, color: 'text.primary', minWidth: 0, maxWidth: '100%', px: 1, ml: -1 }}>
            <Box component="span" sx={{ overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>{book.name}</Box>
          </Button>
          <Box sx={{ flex: 1 }} />
          <HideAmountsButton edge="end" />
        </Toolbar>
      </AppBar>
      <Box component="main" sx={{ p: 2, pt: 2.5, pb: `calc(${NAV_HEIGHT + 88}px + env(safe-area-inset-bottom))` }}>
        <UpdatingNotice />
        <BookInvites />
        {children}
      </Box>
      {canAdd && !pathname.endsWith('/assistant') && (
        <Fab color="primary" aria-label={t('txn.add')} onClick={onAdd}
          sx={{ position: 'fixed', right: 16, bottom: `calc(${bottom} + 16px)`, boxShadow: '0 6px 16px rgba(0,0,0,.18)' }}>
          <AddIcon />
        </Fab>
      )}
      <Paper square elevation={0} sx={{ position: 'fixed', left: 0, right: 0, bottom: 0, zIndex: 'appBar', borderTop: 1, borderColor: 'divider',
        bgcolor: 'background.default', pb: 'env(safe-area-inset-bottom)' }}>
        <BottomNavigation showLabels value={current} sx={{ bgcolor: 'transparent', height: NAV_HEIGHT,
          '& .MuiBottomNavigationAction-root': { color: 'text.disabled' }, '& .Mui-selected': { color: 'primary.main' },
          '& .MuiBottomNavigationAction-label, & .MuiBottomNavigationAction-label.Mui-selected': { fontSize: 11, fontWeight: 500 } }}>
          {main.map((p) => (
            <BottomNavigationAction key={p.to} value={p.to} label={p.label} icon={p.icon} component={RouterLink} to={p.to}
              sx={{ minWidth: 0, px: 0.5, '& .MuiBottomNavigationAction-label': { whiteSpace: 'nowrap' } }} />
          ))}
          <BottomNavigationAction value="more" label={t('nav.more')} icon={<MoreHorizIcon />} onClick={() => setSheet('more')} sx={{ minWidth: 0, px: 0.5 }} />
        </BottomNavigation>
      </Paper>
      <Drawer anchor="bottom" open={sheet === 'books'} onClose={() => setSheet(null)} slotProps={{ paper: { sx: { borderTopLeftRadius: 16, borderTopRightRadius: 16, pb: 'env(safe-area-inset-bottom)' } } }}>
        <List subheader={<ListSubheader sx={{ bgcolor: 'transparent' }}>{t('book.switch')}</ListSubheader>}>
          {open.map((b) => (
            <ListItemButton key={b.id} selected={b.id === book.id} onClick={() => go(`/books/${b.id}`)}>
              <ListItemText primary={b.name} secondary={t(`members.role.${b.role}`)} />
              {b.id === book.id && <CheckIcon color="primary" />}
            </ListItemButton>
          ))}
          <Divider />
          <ListItemButton onClick={() => go('/books/new', { fromApp: true })}>
            <ListItemIcon><AddIcon /></ListItemIcon>
            <ListItemText primary={t('book.new')} />
          </ListItemButton>
        </List>
      </Drawer>
      <Drawer anchor="bottom" open={sheet === 'more'} onClose={() => setSheet(null)} slotProps={{ paper: { sx: { borderTopLeftRadius: 16, borderTopRightRadius: 16, pb: 'env(safe-area-inset-bottom)' } } }}>
        <List>
          {more.map((p) => (
            <ListItemButton key={p.to} selected={pathname === p.to} onClick={() => go(p.to)}>
              <ListItemIcon>{p.icon}</ListItemIcon>
              <ListItemText primary={p.label} />
            </ListItemButton>
          ))}
          <Divider />
          <ListItemButton onClick={() => signOut()}>
            <ListItemIcon><LogoutIcon /></ListItemIcon>
            <ListItemText primary={t('auth.signOut')} />
          </ListItemButton>
        </List>
      </Drawer>
    </Box>
  )
}

function HideAmountsButton({ size, edge }: { size?: 'small'; edge?: 'end' }) {
  const { t } = useTranslation()
  const { hidden, toggle } = useHideAmounts()
  return (
    <IconButton size={size} edge={edge} onClick={toggle} aria-label={t(hidden ? 'common.showAmounts' : 'common.hideAmounts')}
      sx={{ color: 'text.secondary', ...(size === 'small' && { my: -0.5 }) }}>
      {hidden ? <VisibilityOffIcon fontSize={size} /> : <VisibilityIcon fontSize={size} />}
    </IconButton>
  )
}
