import AddIcon from '@mui/icons-material/Add'
import MoreVertIcon from '@mui/icons-material/MoreVert'
import Alert from '@mui/material/Alert'
import Box from '@mui/material/Box'
import Button from '@mui/material/Button'
import Dialog from '@mui/material/Dialog'
import DialogActions from '@mui/material/DialogActions'
import DialogContent from '@mui/material/DialogContent'
import DialogContentText from '@mui/material/DialogContentText'
import DialogTitle from '@mui/material/DialogTitle'
import IconButton from '@mui/material/IconButton'
import List from '@mui/material/List'
import ListItem from '@mui/material/ListItem'
import ListItemButton from '@mui/material/ListItemButton'
import Menu from '@mui/material/Menu'
import MenuItem from '@mui/material/MenuItem'
import Stack from '@mui/material/Stack'
import Typography from '@mui/material/Typography'
import { useState } from 'react'
import { useTranslation } from 'react-i18next'
import { useErrorText } from '../components/errors'
import { Money } from '../components/Money'
import { PageHeader, Section } from '../components/Page'
import { UpcomingList } from '../components/UpcomingList'
import { currentLanguage } from '../i18n'
import { send, type Account, type Book, type Category, type Recurring as Item } from '../lib/api'
import { todayIn } from '../lib/labels'
import { useAccounts, useCategories, useInvalidateBook, useRecurring, useUpcoming } from '../lib/queries'
import { useToast } from '../lib/toast'
import { RecurringDialog } from './RecurringDialog'

const notStarted = (item: Item, today: string) => !item.next_due_on && item.starts_on > today
const rank = (item: Item, today: string) => (item.paused_at || (!item.next_due_on && !notStarted(item, today)) ? 1 : 0)
const firstDay = (item: Item) => item.next_due_on ?? item.starts_on

function sorted(items: Item[], today: string): Item[] {
  return [...items].sort((a, b) => rank(a, today) - rank(b, today) || (rank(a, today) === 0 ? firstDay(a).localeCompare(firstDay(b)) : 0))
}

export function Recurring({ book }: { book: Book }) {
  const { t } = useTranslation()
  const errorText = useErrorText()
  const toast = useToast()
  const invalidate = useInvalidateBook()
  const items = useRecurring(book.id)
  const upcoming = useUpcoming(book.id, 30)
  const accounts = useAccounts(book.id, true)
  const categories = useCategories(book.id, true)
  const canEdit = book.role !== 'viewer'
  const [dialog, setDialog] = useState<{ item: Item | null } | null>(null)
  const [menu, setMenu] = useState<{ el: HTMLElement; item: Item } | null>(null)
  const [menuOpen, setMenuOpen] = useState(false)
  const [deleting, setDeleting] = useState<Item | null>(null)
  const [error, setError] = useState<unknown>(null)
  const [busy, setBusy] = useState(false)
  const date = new Intl.DateTimeFormat(currentLanguage() === 'vi' ? 'vi-VN' : 'en-GB', { day: 'numeric', month: 'short', year: 'numeric' })
  const today = todayIn(book.timezone)
  const accountById = new Map<string, Account>((accounts.data ?? []).map((a) => [a.id, a]))
  const categoryById = new Map<string, Category>((categories.data ?? []).map((c) => [c.id, c]))

  const nameOf = (item: Item) =>
    item.payee || (item.category_id && categoryById.get(item.category_id)?.name) || accountById.get(item.account_id)?.name || ''
  const schedule = (item: Item) => {
    const every = item.every === 1 ? t(`recurring.every.${item.unit}`) : t(`recurring.everyN.${item.unit}`, { n: item.every })
    return item.ends_on ? t('recurring.until', { schedule: every, date: date.format(new Date(`${item.ends_on}T00:00:00`)) }) : every
  }
  const when = (item: Item) => {
    if (item.paused_at) return t(item.paused_reason ? `recurring.pausedWhy.${item.paused_reason}` : 'recurring.paused')
    if (item.next_due_on) return t('recurring.next', { date: date.format(new Date(`${item.next_due_on}T00:00:00`)) })
    return notStarted(item, today) ? t('recurring.starts', { date: date.format(new Date(`${item.starts_on}T00:00:00`)) }) : t('recurring.ended')
  }

  async function act(fn: () => Promise<unknown>) {
    setMenuOpen(false)
    setError(null)
    setBusy(true)
    try {
      await fn()
    } catch (err) {
      setError(err)
    } finally {
      setBusy(false)
      await invalidate(book.id)
    }
  }
  const pause = (item: Item) =>
    act(() => send('PATCH', `/v1/books/${book.id}/recurring/${item.id}`, { version: item.version, paused: !item.paused_at }))
  async function remove(item: Item) {
    setDeleting(null)
    await act(async () => {
      await send('DELETE', `/v1/books/${book.id}/recurring/${item.id}?version=${item.version}`)
      toast(t('toast.recurringDeleted'))
    })
  }

  return (
    <Stack spacing={2}>
      <PageHeader title={t('recurring.title')} bookId={book.id}>
        {canEdit && (
          <Button variant="contained" startIcon={<AddIcon />} onClick={() => setDialog({ item: null })}>{t('recurring.new')}</Button>
        )}
      </PageHeader>
      {error ? <Alert severity="error">{errorText(error)}</Alert> : null}
      {upcoming.data && (upcoming.data.length > 0 || !!items.data?.length) && (
        <Section title={t('upcoming.title')}>
          <UpcomingList book={book} items={upcoming.data} empty={t('upcoming.empty')} />
        </Section>
      )}
      {items.data?.length === 0 && <Typography color="textSecondary">{t('recurring.empty')}</Typography>}
      {accounts.data && <List disablePadding>
        {sorted(items.data ?? [], today).map((item) => {
          const name = nameOf(item)
          const currency = accountById.get(item.account_id)?.currency ?? book.base_currency
          const body = (
            <Box sx={{ flex: 1, minWidth: 0, py: 0.5 }}>
              <Stack direction="row" sx={{ gap: 2, justifyContent: 'space-between', alignItems: 'baseline' }}>
                <Typography noWrap sx={{ minWidth: 0 }}>{name}</Typography>
                <Money amount={item.type === 'expense' ? -item.amount : item.amount} currency={currency}
                  kind={item.type === 'transfer' ? 'transfer' : 'flow'} sign />
              </Stack>
              <Typography variant="body2" color="textSecondary">
                {[schedule(item), when(item), t(`recurring.mode.${item.mode}`)].join(' · ')}
              </Typography>
            </Box>
          )
          return (
            <ListItem key={item.id} disablePadding divider sx={{ opacity: item.paused_at ? 0.7 : 1 }}
              secondaryAction={canEdit && (
                <IconButton edge="end" size="small" aria-label={t('recurring.actionsFor', { name })} disabled={busy}
                  onClick={(e) => { setMenu({ el: e.currentTarget, item }); setMenuOpen(true) }}>
                  <MoreVertIcon fontSize="small" />
                </IconButton>
              )}>
              {canEdit ? (
                <ListItemButton sx={{ px: 0, pr: 6 }} onClick={() => setDialog({ item })}>{body}</ListItemButton>
              ) : (
                <Box sx={{ width: '100%' }}>{body}</Box>
              )}
            </ListItem>
          )
        })}
      </List>}
      <Menu anchorEl={menu?.el} open={!!menu && menuOpen} onClose={() => setMenuOpen(false)}>
        <MenuItem onClick={() => { setDialog({ item: menu!.item }); setMenuOpen(false) }}>{t('common.edit')}</MenuItem>
        <MenuItem onClick={() => menu && pause(menu.item)}>{t(menu?.item.paused_at ? 'recurring.resume' : 'recurring.pause')}</MenuItem>
        <MenuItem onClick={() => { setDeleting(menu!.item); setMenuOpen(false) }} sx={{ color: 'error.main' }}>{t('recurring.delete')}</MenuItem>
      </Menu>
      <Dialog open={!!deleting} onClose={() => setDeleting(null)}>
        <DialogTitle>{t('recurring.deleteTitle', { name: deleting ? nameOf(deleting) : '' })}</DialogTitle>
        <DialogContent><DialogContentText>{t('recurring.deleteText')}</DialogContentText></DialogContent>
        <DialogActions>
          <Button onClick={() => setDeleting(null)}>{t('common.cancel')}</Button>
          <Button color="error" onClick={() => deleting && remove(deleting)}>{t('recurring.delete')}</Button>
        </DialogActions>
      </Dialog>
      {dialog && <RecurringDialog book={book} item={dialog.item} onClose={() => setDialog(null)} />}
    </Stack>
  )
}
