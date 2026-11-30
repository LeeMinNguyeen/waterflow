import ArrowBackIcon from '@mui/icons-material/ArrowBack'
import CloseIcon from '@mui/icons-material/Close'
import Alert from '@mui/material/Alert'
import Box from '@mui/material/Box'
import Button from '@mui/material/Button'
import Dialog from '@mui/material/Dialog'
import DialogContent from '@mui/material/DialogContent'
import DialogTitle from '@mui/material/DialogTitle'
import IconButton from '@mui/material/IconButton'
import MenuItem from '@mui/material/MenuItem'
import Stack from '@mui/material/Stack'
import TextField from '@mui/material/TextField'
import Typography from '@mui/material/Typography'
import { useTheme } from '@mui/material/styles'
import useMediaQuery from '@mui/material/useMediaQuery'
import { useId, useRef, useState, type FormEvent } from 'react'
import { useTranslation } from 'react-i18next'
import { AmountField } from '../components/AmountField'
import { DateField } from '../components/DateField'
import { DialogFooter } from '../components/DialogFooter'
import { useErrorText } from '../components/errors'
import { currentLanguage } from '../i18n'
import { send, type Account, type Book, type UpcomingItem } from '../lib/api'
import { todayIn } from '../lib/labels'
import { amountText, parseAmount } from '../lib/money'
import { useAccounts, useCurrencies, useInvalidateBook } from '../lib/queries'
import { useToast } from '../lib/toast'
import { newId } from '../lib/uuid'

export function PayDialog({ book, item, onClose }: { book: Book; item: UpcomingItem; onClose: () => void }) {
  const accounts = useAccounts(book.id, true)
  const currencies = useCurrencies()
  if (!accounts.data || !currencies.data) return null
  return <PayForm book={book} item={item} accounts={accounts.data} minor={currencies.data.get(item.currency)?.minor_unit ?? 0} onClose={onClose} />
}

function PayForm({ book, item, accounts, minor, onClose }: {
  book: Book; item: UpcomingItem; accounts: Account[]; minor: number; onClose: () => void
}) {
  const { t } = useTranslation()
  const errorText = useErrorText()
  const toast = useToast()
  const invalidate = useInvalidateBook()
  const lang = currentLanguage()
  const phone = useMediaQuery(useTheme().breakpoints.down('sm'))
  const titleId = useId()
  const id = useRef(newId())
  const [amount, setAmount] = useState(() => amountText(item.amount, minor, lang))
  const [account, setAccount] = useState(item.account_id)
  const [date, setDate] = useState(() => todayIn(book.timezone))
  const [badDate, setBadDate] = useState(false)
  const [error, setError] = useState<unknown>(null)
  const [busy, setBusy] = useState(false)

  const transfer = item.type === 'transfer'
  const options = accounts.filter((a) => a.currency === item.currency && (!a.archived_at || a.id === item.account_id))
  const parsed = parseAmount(amount, minor, lang)
  const ready = !!parsed && parsed > 0 && !!date && !badDate
  const day = new Intl.DateTimeFormat(lang === 'vi' ? 'vi-VN' : 'en-GB', { day: 'numeric', month: 'short' }).format(new Date(`${item.due_on}T00:00:00`))
  const title = t('upcoming.payTitle', { name: item.name, date: day })

  async function submit(e: FormEvent) {
    e.preventDefault()
    if (!ready || busy) return
    setBusy(true)
    setError(null)
    try {
      await send('POST', `/v1/books/${book.id}/recurring/${item.recurring_id}/pay`, {
        id: id.current, due_on: item.due_on, amount: parsed, occurred_on: date, ...(account !== item.account_id && { account_id: account }),
      })
      toast(t('toast.txnSaved'))
      onClose()
    } catch (err) {
      setError(err)
    } finally {
      setBusy(false)
      await invalidate(book.id)
    }
  }

  const fields = (
    <Stack spacing={2}>
      <AmountField label={t('txn.amount')} required big value={amount} onChange={setAmount} minorUnit={minor} unit={item.currency} />
      {!transfer && (
        <TextField select required label={t('txn.account')} value={account} onChange={(e) => setAccount(e.target.value)}>
          {options.map((a) => <MenuItem key={a.id} value={a.id}>{a.name}</MenuItem>)}
        </TextField>
      )}
      <DateField label={t('txn.date')} required value={date} onChange={setDate} onInvalid={setBadDate} />
      {error ? <Alert severity="error">{errorText(error)}</Alert> : null}
    </Stack>
  )

  if (phone) {
    return (
      <Dialog open onClose={onClose} fullScreen aria-labelledby={titleId} slotProps={{ paper: { component: 'form', onSubmit: submit } }}>
        <Stack direction="row" sx={{ alignItems: 'center', minHeight: 56, px: 0.5, gap: 0.5 }}>
          <IconButton aria-label={t('common.close')} onClick={onClose} sx={{ color: 'text.primary' }}><ArrowBackIcon /></IconButton>
          <Typography id={titleId} component="h2" noWrap sx={{ fontSize: 18, fontWeight: 600, px: 1 }}>{title}</Typography>
        </Stack>
        <DialogContent sx={{ px: 2, pt: 1 }}>{fields}</DialogContent>
        <Box sx={{ px: 2, pt: 1.5, pb: 'calc(16px + env(safe-area-inset-bottom))' }}>
          <Button type="submit" variant="contained" fullWidth loading={busy} disabled={!ready} sx={{ minHeight: 52, borderRadius: 999, fontSize: 16, fontWeight: 600 }}>
            {t('txn.save')}
          </Button>
        </Box>
      </Dialog>
    )
  }
  return (
    <Dialog open onClose={onClose} fullWidth maxWidth="xs" aria-labelledby={titleId} slotProps={{ paper: { component: 'form', onSubmit: submit } }}>
      <DialogTitle id={titleId} sx={{ pr: 7 }}>
        {title}
        <IconButton size="small" aria-label={t('common.close')} onClick={onClose} sx={{ position: 'absolute', right: 16, top: 18 }}>
          <CloseIcon fontSize="small" />
        </IconButton>
      </DialogTitle>
      <DialogContent><Box sx={{ pt: 1 }}>{fields}</Box></DialogContent>
      <DialogFooter>
        <Box sx={{ flex: 1 }} />
        <Button onClick={onClose}>{t('common.cancel')}</Button>
        <Button type="submit" variant="contained" loading={busy} disabled={!ready}>{t('txn.save')}</Button>
      </DialogFooter>
    </Dialog>
  )
}
