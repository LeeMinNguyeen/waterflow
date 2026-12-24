import AddIcon from '@mui/icons-material/Add'
import MoreVertIcon from '@mui/icons-material/MoreVert'
import Alert from '@mui/material/Alert'
import Box from '@mui/material/Box'
import Button from '@mui/material/Button'
import CircularProgress from '@mui/material/CircularProgress'
import Dialog from '@mui/material/Dialog'
import DialogContent from '@mui/material/DialogContent'
import DialogTitle from '@mui/material/DialogTitle'
import Drawer from '@mui/material/Drawer'
import FormControlLabel from '@mui/material/FormControlLabel'
import IconButton from '@mui/material/IconButton'
import List from '@mui/material/List'
import ListSubheader from '@mui/material/ListSubheader'
import ListItemButton from '@mui/material/ListItemButton'
import ListItemText from '@mui/material/ListItemText'
import Menu from '@mui/material/Menu'
import MenuItem from '@mui/material/MenuItem'
import Stack from '@mui/material/Stack'
import Switch from '@mui/material/Switch'
import TextField from '@mui/material/TextField'
import Typography from '@mui/material/Typography'
import useMediaQuery from '@mui/material/useMediaQuery'
import { useTheme } from '@mui/material/styles'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { useEffect, useRef, useState, type FormEvent, type ReactNode } from 'react'
import { useTranslation } from 'react-i18next'
import { Link as RouterLink, useSearchParams } from 'react-router'
import { DialogFooter } from '../components/DialogFooter'
import { DraftCard } from '../components/DraftCard'
import { useErrorText } from '../components/errors'
import { PageHeader } from '../components/Page'
import { currentLanguage } from '../i18n'
import { useAi } from '../lib/ai'
import { api, ApiError, send, stream, type AssistantChat, type AssistantMessage, type AssistantStatus, type AssistantTool, type Book } from '../lib/api'
import { readLabel } from '../lib/assistantTools'
import { useInvalidateBook } from '../lib/queries'
import { newId } from '../lib/uuid'

type Live = { chat: string; fresh: boolean; question: string; text: string; tools: AssistantTool[] }
const ANSWER_MS = 600_000

function dayLabel(at: string, language: string) {
  const day = (d: Date) => Date.UTC(d.getFullYear(), d.getMonth(), d.getDate())
  const when = new Date(at)
  const ago = (day(new Date()) - day(when)) / 86_400_000
  return ago <= 1 ? new Intl.RelativeTimeFormat(language, { numeric: 'auto' }).format(-Math.max(ago, 0), 'day')
    : when.toLocaleDateString(language, { day: 'numeric', month: 'short' })
}

export function Assistant({ book }: { book: Book }) {
  const { t } = useTranslation()
  const errorText = useErrorText()
  const qc = useQueryClient()
  const invalidateBook = useInvalidateBook()
  const theme = useTheme()
  const wide = useMediaQuery(theme.breakpoints.up('md'))
  const [params, setParams] = useSearchParams()
  const chatId = params.get('chat')
  const [text, setText] = useState('')
  const [live, setLive] = useState<Live | null>(null)
  const [error, setError] = useState<unknown>(null)
  const [list, setList] = useState(false)
  const [menu, setMenu] = useState<HTMLElement | null>(null)
  const [dialog, setDialog] = useState<'rename' | 'share' | 'delete' | null>(null)
  const end = useRef<HTMLDivElement>(null)

  const url = `/v1/books/${book.id}/assistant`
  const key = ['books', book.id, 'assistant'] as const
  const chatQuery = (id: string) => ({ queryKey: [...key, 'chat', id], queryFn: () => api<{ messages: AssistantMessage[] } & AssistantChat>(`${url}/chats/${id}`) })
  const status = useQuery({ queryKey: [...key, 'status'], queryFn: () => api<AssistantStatus>(url) })
  const chats = useQuery({ queryKey: [...key, 'chats'], queryFn: () => api<AssistantChat[]>(`${url}/chats`) })
  const chat = useQuery({
    ...chatQuery(chatId ?? ''),
    enabled: !!chatId,
    // A question with no answer yet was asked elsewhere, or before this page was opened again.
    refetchInterval: (q) => {
      const last = q.state.data?.messages.at(-1)
      return last?.role === 'user' && Date.now() - Date.parse(last.created_at) < ANSWER_MS ? 3_000 : 60_000
    },
  })
  // Stopped being shared, or deleted, while it was open.
  const gone = chat.error instanceof ApiError && chat.error.status === 404
  const current = chatId && !gone ? chat.data : undefined
  const theirs = current && !current.mine ? current : null
  const shown = live && (live.chat === chatId || (!chatId && live.fresh)) ? live : null
  let messages = current?.messages ?? []
  const last = messages.at(-1)
  if (shown && last?.role === 'user' && last.content === shown.question) messages = messages.slice(0, -1)
  const s = status.data
  // Whose chat this is isn't known until it has loaded.
  const unknown = !!chatId && !current && !shown
  const canAsk = !!s?.on && !!s.key && !gone && !theirs && !unknown
  const canEdit = book.role !== 'viewer'
  const noProvider = useAi().data?.providers.length === 0
  const notReady = chatId || shown || !s ? null : !s.on ? (book.role === 'owner' ? 'off' as const : null) : !s.key ? 'key' as const : null

  useEffect(() => {
    end.current?.scrollIntoView?.({ block: 'end' })
  }, [messages.length, shown?.text])

  const open = (id: string | null) => {
    setList(false)
    setError(null)
    setParams(id ? { chat: id } : {})
  }
  const refresh = () => qc.invalidateQueries({ queryKey: key })
  const changed = () => Promise.all([refresh(), invalidateBook(book.id)])

  async function ask(e?: FormEvent) {
    e?.preventDefault()
    const content = text.trim()
    if (!content || live || !canAsk) return
    const id = chatId ?? newId()
    setText('')
    setError(null)
    setLive({ chat: id, fresh: !chatId, question: content, text: '', tools: [] })
    let accepted = false
    let saved = false
    try {
      await stream(`${url}/chats/${id}/messages`, { content }, (event) => {
        if (event.type === 'text') setLive((l) => l && { ...l, text: l.text + event.text })
        if (event.type === 'tool') setLive((l) => l && { ...l, tools: [...l.tools, event] })
        if (event.type === 'draft') saved ||= event.saved
      }, () => {
        accepted = true
        if (!chatId) setParams({ chat: id }, { replace: true })
      })
    } catch (err) {
      setError(err)
      if (!accepted) setText(content)
    }
    if (accepted) await qc.fetchQuery({ ...chatQuery(id), staleTime: 0 }).catch(setError)
    setLive(null)
    await (saved ? changed() : refresh())
  }

  async function act(fn: () => Promise<unknown>) {
    setDialog(null)
    setError(null)
    try {
      await fn()
    } catch (err) {
      setError(err)
    }
    await refresh()
  }

  const reads = (tools: AssistantTool[]) => tools.map((tool, i) => {
    const label = readLabel(tool, t, currentLanguage())
    return label && <Typography key={i} variant="caption" color="textSecondary" component="div">{label}</Typography>
  })
  const question = (content: string) => (
    <Box sx={{ alignSelf: 'flex-end', maxWidth: '85%', bgcolor: 'background.subtle', borderRadius: 2, px: 1.5, py: 1, whiteSpace: 'pre-wrap', overflowWrap: 'anywhere' }}>
      {content}
    </Box>
  )
  // Plain text on purpose: a link or an image in an answer could carry data out.
  const answer = (content: string, above: ReactNode, below?: ReactNode) => (
    <Stack spacing={1}>
      <div>{above}</div>
      {content && <Typography sx={{ whiteSpace: 'pre-wrap', overflowWrap: 'anywhere' }}>{content}</Typography>}
      {below}
    </Stack>
  )

  const rows = (mine: boolean) => chats.data?.filter((c) => c.mine === mine).map((c) => (
    <ListItemButton key={c.id} selected={c.id === chatId} onClick={() => open(c.id)} sx={{ borderRadius: 1 }}>
      <ListItemText primary={c.title} slotProps={{ primary: { noWrap: true }, secondary: { noWrap: true } }}
        secondary={[mine ? c.shared && t('assistant.shared') : c.author, dayLabel(c.last_message_at, currentLanguage())].filter(Boolean).join(' · ')} />
    </ListItemButton>
  ))
  const others = chats.data?.some((c) => !c.mine)
  const chatList = (
    <>
      <List disablePadding aria-label={t('assistant.chats')} subheader={others ? <ListSubheader disableSticky>{t('assistant.yours')}</ListSubheader> : undefined}>
        {rows(true)}
        {chats.data?.every((c) => !c.mine) && <Typography variant="body2" color="textSecondary" sx={{ px: 2, py: 1 }}>{t('assistant.noChats')}</Typography>}
      </List>
      {others && (
        <List disablePadding aria-label={t('assistant.others')} subheader={<ListSubheader disableSticky>{t('assistant.others')}</ListSubheader>}>
          {rows(false)}
        </List>
      )}
    </>
  )

  return (
    <Stack spacing={2}>
      <PageHeader title={t('nav.assistant')}>
        <Stack direction="row" spacing={1}>
          {!wide && <Button color="inherit" onClick={() => setList(true)}>{t('assistant.chats')}</Button>}
          <Button variant="outlined" startIcon={<AddIcon />} onClick={() => open(null)}>{t('assistant.newChat')}</Button>
        </Stack>
      </PageHeader>
      <Stack direction="row" spacing={4} sx={{ alignItems: 'flex-start' }}>
        <Stack spacing={2} sx={{ flex: 1, minWidth: 0, maxWidth: 760, minHeight: '60dvh' }}>
          {current && (
            <Stack direction="row" sx={{ alignItems: 'center', gap: 1 }}>
              <Box sx={{ flex: 1, minWidth: 0 }}>
                <Typography variant="h2" noWrap>{current.title}</Typography>
                {(theirs || current.shared) && (
                  <Typography variant="caption" color="textSecondary">
                    {theirs ? t('assistant.sharedBy', { name: theirs.author }) : t('assistant.shared')}
                  </Typography>
                )}
              </Box>
              {current.mine && (
                <IconButton size="small" aria-label={t('assistant.chatActions')} onClick={(e) => setMenu(e.currentTarget)}>
                  <MoreVertIcon fontSize="small" />
                </IconButton>
              )}
            </Stack>
          )}
          {notReady && (
            <Stack spacing={1} sx={{ alignItems: 'flex-start' }}>
              <Typography variant="h2">{t(`assistant.${notReady}Title`, { book: book.name })}</Typography>
              <Typography color="textSecondary">{t(notReady === 'key' && noProvider ? 'aiKey.noProvider' : `assistant.${notReady}Text`)}</Typography>
              {!(notReady === 'key' && noProvider) && <Button variant="contained" component={RouterLink} to={`/books/${book.id}/settings/${notReady === 'off' ? 'book/ai' : 'you/ai-apps'}`}>
                {t(`assistant.${notReady}Action`)}
              </Button>}
            </Stack>
          )}
          {!notReady && s?.on && canEdit && !theirs && !unknown && (
            <Box>
              <FormControlLabel label={t('assistant.autoSave')} control={
                <Switch size="small" checked={s.auto_save} onChange={(e) => act(() => send('PUT', `${url}/auto-save`, { on: e.target.checked }))} />} />
              <Typography variant="caption" color="textSecondary" component="div">{t('assistant.autoSaveHint')}</Typography>
            </Box>
          )}
          {!notReady && !theirs && s && !s.on && <Alert severity="info">{t('errors.ai_off')}</Alert>}
          {!notReady && !theirs && s?.on && !s.key && <Alert severity="info">{t('errors.ai_no_key')}</Alert>}
          {chat.error ? <Alert severity="error">{errorText(chat.error)}</Alert> : null}
          {!notReady && !chatId && !shown && <Typography color="textSecondary">{t('assistant.intro')}</Typography>}
          <Stack spacing={2} sx={{ flex: 1 }} aria-live="polite">
            {messages.map((m) => (
              <Stack key={m.id} spacing={1}>
                {m.role === 'user' ? question(m.content) : answer(m.content, reads(m.tools), (
                  <>
                    {m.drafts.map((d) => <DraftCard key={d.id} bookId={book.id} chatId={chatId!} draft={d} canSave={canEdit && !theirs} onChanged={changed} />)}
                    {m.error && <Alert severity="error">{errorText(new ApiError(0, m.error))}</Alert>}
                  </>
                ))}
              </Stack>
            ))}
            {shown && (
              <>
                {question(shown.question)}
                {answer(shown.text, reads(shown.tools), <CircularProgress size={18} aria-label={t('assistant.answering')} />)}
              </>
            )}
          </Stack>
          {error ? <Alert severity="error">{errorText(error)}</Alert> : null}
          {theirs && <Typography color="textSecondary" variant="body2">{t('assistant.onlyAuthor', { name: theirs.author })}</Typography>}
          {!notReady && !theirs && !gone && !unknown && <Box component="form" onSubmit={ask} sx={{ position: 'sticky', bottom: { xs: 'calc(64px + env(safe-area-inset-bottom))', md: 0 }, bgcolor: 'background.default', py: 1 }}>
            <Stack direction="row" spacing={1} sx={{ alignItems: 'flex-end' }}>
              <TextField fullWidth multiline maxRows={6} size="small" value={text} disabled={!canAsk}
                placeholder={t('assistant.ask')} slotProps={{ htmlInput: { 'aria-label': t('assistant.ask'), maxLength: 4000 } }}
                onChange={(e) => setText(e.target.value)}
                onKeyDown={(e) => {
                  if (e.key !== 'Enter' || e.shiftKey || e.nativeEvent.isComposing) return
                  e.preventDefault()
                  void ask()
                }} />
              <Button type="submit" variant="contained" disabled={!canAsk || !text.trim() || !!live}>{t('assistant.send')}</Button>
            </Stack>
            <Typography variant="caption" color="textSecondary" component="div" sx={{ mt: 0.5 }}>{t('assistant.disclaimer')}</Typography>
            {s?.key === 'server' && (
              <Typography variant="caption" color="textSecondary" component="div">{t('assistant.used', { used: s.questions_used, limit: s.monthly_limit })}</Typography>
            )}
          </Box>}
          <Box ref={end} sx={{ scrollMarginBottom: { xs: 96, md: 0 } }} />
        </Stack>
        {wide && (
          <Box sx={{ width: 240, flexShrink: 0 }}>{chatList}</Box>
        )}
      </Stack>
      <Drawer anchor="bottom" open={!wide && list} onClose={() => setList(false)}
        slotProps={{ paper: { sx: { borderTopLeftRadius: 16, borderTopRightRadius: 16, maxHeight: '70dvh', p: 1, pb: 'env(safe-area-inset-bottom)' } } }}>
        {chatList}
      </Drawer>
      <Menu anchorEl={menu} open={!!menu} onClose={() => setMenu(null)}>
        {current?.shared
          ? <MenuItem onClick={() => { setMenu(null); void act(() => send('PUT', `${url}/chats/${current.id}/shared`, { on: false })) }}>{t('assistant.stopSharing')}</MenuItem>
          : <MenuItem onClick={() => { setMenu(null); setDialog('share') }}>{t('assistant.share')}</MenuItem>}
        <MenuItem onClick={() => { setMenu(null); setDialog('rename') }}>{t('assistant.rename')}</MenuItem>
        <MenuItem sx={{ color: 'error.main' }} onClick={() => { setMenu(null); setDialog('delete') }}>{t('assistant.delete')}</MenuItem>
      </Menu>
      {dialog && current && (
        <Dialog open onClose={() => setDialog(null)} fullWidth maxWidth="xs">
          <Box component="form" onSubmit={(e: FormEvent<HTMLFormElement>) => {
            e.preventDefault()
            const title = String(new FormData(e.currentTarget).get('title') ?? '').trim()
            void act(async () => {
              if (dialog === 'rename') await send('PATCH', `${url}/chats/${current.id}`, { title })
              else if (dialog === 'share') await send('PUT', `${url}/chats/${current.id}/shared`, { on: true })
              else {
                await send('DELETE', `${url}/chats/${current.id}`)
                open(null)
              }
            })
          }}>
            <DialogTitle>{dialog === 'share' ? t('assistant.shareTitle', { book: book.name }) : t(`assistant.${dialog}`)}</DialogTitle>
            <DialogContent>
              {dialog === 'rename'
                ? <TextField autoFocus required fullWidth name="title" label={t('assistant.title')} defaultValue={current.title} margin="dense" slotProps={{ htmlInput: { maxLength: 100 } }} />
                : dialog === 'share'
                  ? <Stack spacing={1}><Typography>{t('assistant.shareWho')}</Typography><Typography>{t('assistant.shareAsk')}</Typography></Stack>
                  : <Typography>{t('assistant.deleteConfirm', { title: current.title })}</Typography>}
            </DialogContent>
            <DialogFooter>
              <Box sx={{ flex: 1 }} />
              <Button color="inherit" onClick={() => setDialog(null)}>{t('common.cancel')}</Button>
              <Button type="submit" variant="contained" color={dialog === 'delete' ? 'error' : 'primary'}>{t(dialog === 'rename' ? 'assistant.save' : dialog === 'share' ? 'assistant.shareChat' : 'assistant.delete')}</Button>
            </DialogFooter>
          </Box>
        </Dialog>
      )}
    </Stack>
  )
}
