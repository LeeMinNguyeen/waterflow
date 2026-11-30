import Box from '@mui/material/Box'
import Button from '@mui/material/Button'
import IconButton from '@mui/material/IconButton'
import List from '@mui/material/List'
import ListItem from '@mui/material/ListItem'
import ListItemButton from '@mui/material/ListItemButton'
import Menu from '@mui/material/Menu'
import MenuItem from '@mui/material/MenuItem'
import Stack from '@mui/material/Stack'
import Typography from '@mui/material/Typography'
import MoreVertIcon from '@mui/icons-material/MoreVert'
import { useState } from 'react'
import { useTranslation } from 'react-i18next'
import { currentLanguage } from '../i18n'
import { send, type Book, type UpcomingItem } from '../lib/api'
import { shiftDay, todayIn } from '../lib/labels'
import { useAccounts, useInvalidateBook } from '../lib/queries'
import { useToast } from '../lib/toast'
import { AccountDialog } from '../pages/AccountDialog'
import { PayDialog } from '../pages/PayDialog'
import { useErrorText } from './errors'
import { Money } from './Money'

const rowKey = (item: UpcomingItem) => `${item.recurring_id ?? `${item.kind}-${item.account_id}`}-${item.due_on}`

export function UpcomingList({ book, items, limit, empty }: { book: Book; items: UpcomingItem[]; limit?: number; empty: string }) {
  const { t } = useTranslation()
  const toast = useToast()
  const errorText = useErrorText()
  const invalidate = useInvalidateBook()
  const accounts = useAccounts(book.id, true)
  const canEdit = book.role !== 'viewer'
  const [paying, setPaying] = useState<UpcomingItem | null>(null)
  const [viewing, setViewing] = useState<string | null>(null)
  const [menu, setMenu] = useState<{ el: HTMLElement; item: UpcomingItem } | null>(null)
  const [menuOpen, setMenuOpen] = useState(false)
  const today = todayIn(book.timezone)
  const dayFmt = new Intl.DateTimeFormat(currentLanguage() === 'vi' ? 'vi-VN' : 'en-GB', { day: 'numeric', month: 'short' })
  const short = (on: string) => dayFmt.format(new Date(`${on}T00:00:00`))
  const when = (item: UpcomingItem) => {
    if (item.overdue) return t('upcoming.overdueOn', { date: short(item.due_on) })
    if (item.due_on === today) return t('txn.today')
    return item.due_on === shiftDay(today, 1) ? t('upcoming.tomorrow') : short(item.due_on)
  }
  const kindLabel = (item: UpcomingItem) =>
    item.kind === 'card' ? t('upcoming.cardBill') : item.kind === 'loan' ? t('upcoming.loanInstallment') : t(`recurring.mode.${item.mode}`)
  const shown = limit === undefined ? items : items.slice(0, limit)
  const payColumn = canEdit && shown.some((i) => i.mode === 'remind')
  const account = viewing ? accounts.data?.find((a) => a.id === viewing) : undefined

  async function skip(item: UpcomingItem) {
    setMenuOpen(false)
    const path = `/v1/books/${book.id}/recurring/${item.recurring_id}/skip`
    try {
      await send('POST', path, { due_on: item.due_on })
      toast(t('upcoming.skipped'), {
        label: t('txn.undo'),
        run: async () => {
          try {
            await send('DELETE', `${path}/${item.due_on}`)
          } catch (err) {
            toast(errorText(err))
          } finally {
            await invalidate(book.id)
          }
        },
      })
    } catch (err) {
      toast(errorText(err))
    } finally {
      await invalidate(book.id)
    }
  }

  if (items.length === 0) return <Typography color="textSecondary">{empty}</Typography>
  return (
    <>
      <List disablePadding>
        {shown.map((item) => {
          const bill = item.kind !== 'recurring'
          const body = (
            <Stack direction="row" sx={{ alignItems: 'center', gap: 1, flex: 1, minWidth: 0, minHeight: 52, py: 0.75 }}>
              <Box sx={{ flex: 1, minWidth: 0, overflowWrap: 'anywhere' }}>
                <Typography>{item.name}</Typography>
                <Typography variant="caption" color="textSecondary" component="div">{item.kind === 'recurring' ? `${item.account} · ${kindLabel(item)}` : kindLabel(item)}</Typography>
              </Box>
              <Box sx={{ textAlign: 'right' }}>
                <Money amount={item.type === 'income' ? item.amount : -item.amount} currency={item.currency}
                  kind={item.type === 'transfer' ? 'transfer' : 'flow'} sign />
                <Typography variant="caption" component="div" sx={{ color: item.overdue ? 'error.main' : 'text.secondary', whiteSpace: 'nowrap' }}>
                  {when(item)}
                </Typography>
              </Box>
            </Stack>
          )
          const actions = canEdit && (
            <Stack direction="row" sx={{ alignItems: 'center' }}>
              {payColumn && (
                <Box sx={{ width: 48, display: 'flex', justifyContent: 'center' }}>
                  {item.mode === 'remind' && (
                    <Button sx={{ color: 'primary.main', minWidth: 0, px: 1.25 }} onClick={() => setPaying(item)}>{t('upcoming.pay')}</Button>
                  )}
                </Box>
              )}
              <Box sx={{ width: 32, display: 'flex', justifyContent: 'center' }}>
                {!bill && (
                  <IconButton size="small" aria-label={t('upcoming.actionsFor', { name: item.name })} sx={{ width: 32, height: 36 }}
                    onClick={(e) => { setMenu({ el: e.currentTarget, item }); setMenuOpen(true) }}>
                    <MoreVertIcon fontSize="small" />
                  </IconButton>
                )}
              </Box>
            </Stack>
          )
          return (
            <ListItem key={rowKey(item)} disablePadding divider sx={{ gap: 1, '&:last-of-type': { borderBottom: 0 } }}>
              {bill ? (
                <ListItemButton sx={{ px: 0, gap: 1 }} onClick={() => setViewing(item.account_id)}>{body}{actions}</ListItemButton>
              ) : (
                <>{body}{actions}</>
              )}
            </ListItem>
          )
        })}
      </List>
      <Menu anchorEl={menu?.el} open={!!menu && menuOpen} onClose={() => setMenuOpen(false)}>
        {menu?.item.mode === 'auto' && (
          <MenuItem onClick={() => { setPaying(menu.item); setMenuOpen(false) }}>{t('upcoming.recordNow')}</MenuItem>
        )}
        <MenuItem onClick={() => menu && skip(menu.item)}>{t('upcoming.skip')}</MenuItem>
      </Menu>
      {paying && <PayDialog book={book} item={paying} onClose={() => setPaying(null)} />}
      {account && <AccountDialog key={account.id} book={book} account={account} editing={false} onClose={() => setViewing(null)} />}
    </>
  )
}
