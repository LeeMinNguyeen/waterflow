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
import ToggleButton from '@mui/material/ToggleButton'
import ToggleButtonGroup from '@mui/material/ToggleButtonGroup'
import Typography from '@mui/material/Typography'
import { useTheme } from '@mui/material/styles'
import useMediaQuery from '@mui/material/useMediaQuery'
import { useId, useMemo, useRef, useState, type FormEvent } from 'react'
import { useTranslation } from 'react-i18next'
import { AmountField } from '../components/AmountField'
import { CategoryPicker } from '../components/CategoryPicker'
import { CountNextMonthField } from '../components/CountNextMonthField'
import { DateField } from '../components/DateField'
import { DialogFooter } from '../components/DialogFooter'
import { useErrorText } from '../components/errors'
import { CategoryPills, Pill } from '../components/PhoneForm'
import { currentLanguage } from '../i18n'
import {
  ApiError, categoryKindFor, recurringUnits, send, type Account, type Book, type Recurring, type RecurringMode, type RecurringUnit,
} from '../lib/api'
import { categoryTree } from '../lib/categories'
import { monthAfter } from '../lib/countedOn'
import { todayIn } from '../lib/labels'
import { amountText, parseAmount } from '../lib/money'
import { useAccounts, useCategories, useCurrencies, useInvalidateBook } from '../lib/queries'
import { useToast } from '../lib/toast'
import { newId } from '../lib/uuid'

type Type = Recurring['type']
const TYPES: Type[] = ['expense', 'income', 'transfer']
const MODES: RecurringMode[] = ['auto', 'remind']

type Form = {
  type: Type
  account: string
  toAccount: string
  amount: string
  category: string
  payee: string
  note: string
  countNext: boolean
  mode: RecurringMode
  every: string
  unit: RecurringUnit
  startsOn: string
  endsOn: string
}

export function RecurringDialog({ book, item, onClose }: { book: Book; item: Recurring | null; onClose: () => void }) {
  const accounts = useAccounts(book.id, true)
  const categories = useCategories(book.id, true)
  const currencies = useCurrencies()
  if (!accounts.data || !categories.data || !currencies.data) return null
  return <RecurringForm book={book} item={item} accounts={accounts.data} minorOf={(code) => currencies.data.get(code)?.minor_unit ?? 0} onClose={onClose} />
}

function RecurringForm({ book, item, accounts, minorOf, onClose }: {
  book: Book; item: Recurring | null; accounts: Account[]; minorOf: (currency: string) => number; onClose: () => void
}) {
  const { t } = useTranslation()
  const errorText = useErrorText()
  const toast = useToast()
  const invalidate = useInvalidateBook()
  const lang = currentLanguage()
  const phone = useMediaQuery(useTheme().breakpoints.down('sm'))
  const titleId = useId()
  const categoryList = useCategories(book.id, true).data
  const id = useRef(item?.id ?? newId())
  const byId = useMemo(() => new Map(accounts.map((a) => [a.id, a])), [accounts])
  const [form, setForm] = useState<Form>(() => {
    const currency = item ? byId.get(item.account_id)?.currency : undefined
    return {
      type: item?.type ?? 'expense', account: item?.account_id ?? '', toAccount: item?.to_account_id ?? '',
      amount: item ? amountText(item.amount, minorOf(currency ?? book.base_currency), lang) : '', category: item?.category_id ?? '',
      payee: item?.payee ?? '', note: item?.note ?? '', countNext: item?.count_next_month ?? false, mode: item?.mode ?? 'auto',
      every: String(item?.every ?? 1), unit: item?.unit ?? 'month', startsOn: item?.starts_on ?? todayIn(book.timezone), endsOn: item?.ends_on ?? '',
    }
  })
  const [badDates, setBadDates] = useState({ starts: false, ends: false })
  const [error, setError] = useState<unknown>(null)
  const [busy, setBusy] = useState(false)
  const set = (patch: Partial<Form>) => setForm((f) => ({ ...f, ...patch }))

  const transfer = form.type === 'transfer'
  const from = byId.get(form.account)
  const open = accounts.filter((a) => !a.archived_at || a.id === form.account || a.id === form.toAccount)
  const toOptions = open.filter((a) => a.id !== form.account && a.currency === from?.currency)
  const kind = transfer ? null : categoryKindFor[form.type]
  const options = useMemo(
    () => (kind ? categoryTree(categoryList ?? [], kind).filter((r) => !r.category.archived_at || r.category.id === form.category) : []),
    [categoryList, kind, form.category],
  )
  const minor = minorOf(from?.currency ?? book.base_currency)
  const amount = parseAmount(form.amount, minor, lang)
  const every = /^\d+$/.test(form.every) ? Number(form.every) : 0
  const ready = !!from && !!amount && amount > 0 && every >= 1 && every <= 366 && !!form.startsOn && !badDates.starts && !badDates.ends
    && (!form.endsOn || form.endsOn >= form.startsOn) && (!transfer || (!!form.toAccount && toOptions.some((a) => a.id === form.toAccount)))

  function chooseAccount(account: string) {
    const currency = byId.get(account)?.currency
    set({ account, toAccount: byId.get(form.toAccount)?.currency === currency && form.toAccount !== account ? form.toAccount : '' })
  }
  function chooseType(type: Type) {
    if (type !== form.type) set({ type, category: '', toAccount: '', countNext: false })
  }

  async function submit(e: FormEvent) {
    e.preventDefault()
    if (!ready || busy) return
    const fields = {
      type: form.type, account_id: form.account, to_account_id: transfer ? form.toAccount : null, amount,
      category_id: transfer ? null : form.category || null, payee: form.payee.trim() || null, note: form.note.trim() || null,
      count_next_month: transfer ? false : form.countNext, mode: form.mode, every, unit: form.unit, starts_on: form.startsOn,
      ends_on: form.endsOn || null,
    }
    setBusy(true)
    setError(null)
    try {
      if (item) {
        const changed = Object.fromEntries(Object.entries(fields).filter(([key, value]) => value !== item[key as keyof Recurring]))
        await send('PATCH', `/v1/books/${book.id}/recurring/${item.id}`, { version: item.version, ...changed })
      } else {
        await send('POST', `/v1/books/${book.id}/recurring`, { id: id.current, ...Object.fromEntries(Object.entries(fields).filter(([, v]) => v !== null)) })
      }
      toast(t('toast.recurringSaved'))
      onClose()
    } catch (err) {
      setError(err)
      if (err instanceof ApiError && err.status === 409 && err.code === 'conflict') {
        toast(errorText(err))
        onClose()
      }
    } finally {
      setBusy(false)
      await invalidate(book.id)
    }
  }

  const accountField = (label: string, value: string, list: Account[], onChange: (id: string) => void) => (
    <TextField select required label={label} value={byId.has(value) && list.some((a) => a.id === value) ? value : ''} onChange={(e) => onChange(e.target.value)}>
      {list.map((a) => <MenuItem key={a.id} value={a.id}>{a.name}</MenuItem>)}
    </TextField>
  )
  const unitName = (unit: RecurringUnit) => t(`recurring.unit_${unit}`, { count: every || 1 })
  const fields = (
    <Stack spacing={2}>
      {phone ? (
        <Box sx={{ display: 'grid', gridTemplateColumns: 'repeat(3, minmax(0, 1fr))', gap: 1.25 }}>
          {TYPES.map((ty) => (
            <Pill key={ty} look="filled" selected={ty === form.type} aria-pressed={ty === form.type} onClick={() => chooseType(ty)}>{t(`txn.types.${ty}`)}</Pill>
          ))}
        </Box>
      ) : (
        <ToggleButtonGroup exclusive fullWidth value={form.type} onChange={(_, v: Type | null) => v && chooseType(v)}>
          {TYPES.map((ty) => <ToggleButton key={ty} value={ty}>{t(`txn.types.${ty}`)}</ToggleButton>)}
        </ToggleButtonGroup>
      )}
      <AmountField label={t('txn.amount')} required big value={form.amount} onChange={(v) => set({ amount: v })} minorUnit={minor} unit={from?.currency ?? book.base_currency} />
      {accountField(t(transfer ? 'txn.fromAccount' : 'txn.account'), form.account, open, chooseAccount)}
      {transfer && accountField(t('txn.toAccount'), form.toAccount, toOptions, (toAccount) => set({ toAccount }))}
      {kind && (phone ? (
        <CategoryPills rows={options} value={form.category} onChange={(category) => set({ category })} noneLabel={t('txn.noCategory')}
          color={form.type === 'expense' ? 'error.main' : 'success.main'} />
      ) : (
        <CategoryPicker label={t('txn.category')} noneLabel={t('txn.noCategory')} options={options} value={form.category} onChange={(category) => set({ category })} />
      ))}
      <TextField label={t('txn.payee')} value={form.payee} onChange={(e) => set({ payee: e.target.value })} placeholder={t('common.optional')} />
      <TextField label={t('txn.note')} value={form.note} onChange={(e) => set({ note: e.target.value })} multiline minRows={1} maxRows={4} placeholder={t('common.optional')} />
      {!transfer && form.startsOn && (
        <CountNextMonthField checked={form.countNext} countsOn={monthAfter(form.startsOn)} onChange={(countNext) => set({ countNext })} />
      )}
      <TextField select label={t('recurring.modeLabel')} value={form.mode} onChange={(e) => set({ mode: e.target.value as RecurringMode })}>
        {MODES.map((m) => <MenuItem key={m} value={m}>{t(`recurring.modeOptions.${m}`)}</MenuItem>)}
      </TextField>
      <Stack direction="row" spacing={2}>
        <TextField label={t('recurring.everyLabel')} value={form.every} onChange={(e) => set({ every: e.target.value.replace(/\D/g, '').slice(0, 3) })}
          error={!!form.every && !(every >= 1 && every <= 366)} slotProps={{ htmlInput: { inputMode: 'numeric' } }} sx={{ width: 110 }} />
        <TextField select label={t('recurring.unitLabel')} value={form.unit} onChange={(e) => set({ unit: e.target.value as RecurringUnit })} sx={{ flex: 1 }}>
          {recurringUnits.map((u) => <MenuItem key={u} value={u}>{unitName(u)}</MenuItem>)}
        </TextField>
      </Stack>
      <Stack direction={{ xs: 'column', sm: 'row' }} spacing={2}>
        <DateField label={t('recurring.startsOn')} required value={form.startsOn} onChange={(startsOn) => set({ startsOn })}
          onInvalid={(starts) => setBadDates((b) => ({ ...b, starts }))} />
        <DateField label={t('recurring.endsOn')} value={form.endsOn} onChange={(endsOn) => set({ endsOn })}
          onInvalid={(ends) => setBadDates((b) => ({ ...b, ends }))} />
      </Stack>
      {item && <Typography variant="body2" color="textSecondary">{t('recurring.appliesFromToday')}</Typography>}
      {error ? <Alert severity="error">{errorText(error)}</Alert> : null}
    </Stack>
  )
  const title = t(item ? 'recurring.edit' : 'recurring.add')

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
    <Dialog open onClose={onClose} fullWidth maxWidth="sm" slotProps={{ paper: { component: 'form', onSubmit: submit } }}>
      <DialogTitle sx={{ pr: 7 }}>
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
