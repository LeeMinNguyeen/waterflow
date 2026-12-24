import ArrowBackIcon from '@mui/icons-material/ArrowBack'
import ArrowUpwardIcon from '@mui/icons-material/ArrowUpward'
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
import InputBase from '@mui/material/InputBase'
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
import { Link as RouterLink, useNavigate, useSearchParams } from 'react-router'
import { DialogFooter } from '../components/DialogFooter'
import { DraftCard } from '../components/DraftCard'
import { useErrorText } from '../components/errors'
import { Markdown } from '../components/Markdown'
import { ModelMenu } from '../components/ModelMenu'
import { currentLanguage } from '../i18n'
import { sameChoice, useAi } from '../lib/ai'
import { api, ApiError, send, stream, type AssistantChat, type AssistantMessage, type AssistantModel, type AssistantStatus, type AssistantTool, type Book } from '../lib/api'
import { readLabel } from '../lib/assistantTools'
import { useHideAmounts } from '../lib/hideAmounts'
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
  const { hidden, toggle: toggleAmounts } = useHideAmounts()
  const errorText = useErrorText()
  const qc = useQueryClient()
  const invalidateBook = useInvalidateBook()
  const theme = useTheme()
  const wide = useMediaQuery(theme.breakpoints.up('md'))
  const [params, setParams] = useSearchParams()
  const navigate = useNavigate()
  const chatId = params.get('chat')
  const [text, setText] = useState('')
  const [live, setLive] = useState<Live | null>(null)
  const [error, setError] = useState<unknown>(null)
  const [list, setList] = useState(false)
  const [menu, setMenu] = useState<HTMLElement | null>(null)
  // Both belong to one chat: Back or the sidebar can change the chat under them.
  const [pick, setPick] = useState<{ chat: string | null; model: AssistantModel } | null>(null)
  const [drop, setDrop] = useState<{ chat: string; old: string } | null>(null) // a model it could no longer use
  const [dialog, setDialog] = useState<'rename' | 'share' | 'delete' | null>(null)
  const end = useRef<HTMLDivElement>(null)
  const input = useRef<HTMLTextAreaElement>(null)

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
  const ai = useAi().data
  const noProvider = ai?.providers.length === 0 || ai?.own_keys_allowed === false
  const kept = current?.provider_id && current.model ? { provider_id: current.provider_id, model: current.model, own_key: !!current.own_key } : null
  const picked = pick && pick.chat === chatId ? pick.model : null
  const dropped = drop && drop.chat === chatId ? drop.old : null
  const find = (want: typeof kept) => s?.models.find((m) => sameChoice(m, want))
  const model = find(picked) ?? find(kept) ?? s?.default ?? undefined
  const lost = dropped ?? (kept && s && !picked && !find(kept) && !theirs ? kept.model : null)
  const notReady = chatId || shown || !s ? null : !s.on ? (book.role === 'owner' ? 'off' as const : null) : !s.key ? 'key' as const : null

  useEffect(() => {
    end.current?.scrollIntoView?.({ block: 'end' })
  }, [messages.length, shown?.text])

  const open = (id: string | null) => {
    setList(false)
    setError(null)
    setPick(null)
    setDrop(null)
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
    const choice = find(picked) && { provider_id: picked!.provider_id, model: picked!.model, own_key: picked!.own_key }
    const used = picked?.model ?? kept?.model
    try {
      await stream(`${url}/chats/${id}/messages`, { content, ...choice }, (event) => {
        if (event.type === 'model' && used) setDrop({ chat: id, old: used })
        if (event.type === 'text') setLive((l) => l && { ...l, text: l.text + event.text })
        if (event.type === 'tool') setLive((l) => l && { ...l, tools: [...l.tools, event] })
        if (event.type === 'draft') saved ||= event.saved
      }, () => {
        accepted = true
        if (chatId) return
        setPick((p) => p && p.chat === null ? { ...p, chat: id } : p)
        setParams({ chat: id }, { replace: true })
      })
    } catch (err) {
      setError(err)
      if (!accepted) setText(content)
    }
    if (accepted) await qc.fetchQuery({ ...chatQuery(id), staleTime: 0 }).catch(setError)
    setLive(null)
    await (saved ? changed() : refresh())
    // The server names a new chat after its answer.
    if (accepted && !chatId) for (const after of [3000, 12000]) window.setTimeout(refresh, after)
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
  const answer = (content: string, above: ReactNode, below?: ReactNode) => (
    <Stack spacing={1}>
      <div>{above}</div>
      {content && <Markdown text={content} />}
      {below}
    </Stack>
  )

  const rows = (mine: boolean) => chats.data?.filter((c) => c.mine === mine).map((c) => (
    <ListItemButton key={c.id} selected={c.id === chatId} onClick={() => open(c.id)} sx={{ borderRadius: 1, '&.Mui-selected, &.Mui-selected:hover': { bgcolor: 'background.subtle' } }}>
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

  const showSwitch = !notReady && !!s?.on && canEdit && !theirs && !unknown
  const saveSwitch = (on: boolean) => act(() => send('PUT', `${url}/auto-save`, { on }))
  const column = { width: '100%', maxWidth: 960, mx: 'auto', px: { xs: 2, md: 4 } }
  const heading = current && (
    <Box sx={{ flex: 1, minWidth: 0 }}>
      <Typography variant="h2" noWrap>{current.title}</Typography>
      {(theirs || current.shared) && (
        <Typography variant="caption" color="textSecondary">
          {theirs ? t('assistant.sharedBy', { name: theirs.author }) : t('assistant.shared')}
        </Typography>
      )}
    </Box>
  )
  const actions = (!wide || current?.mine) && (
    <IconButton size="small" aria-label={t('assistant.chatActions')} onClick={(e) => setMenu(e.currentTarget)}>
      <MoreVertIcon fontSize="small" />
    </IconButton>
  )
  const item = (label: string, run: () => void, color?: string) => (
    <MenuItem key={label} sx={{ color }} onClick={() => { setMenu(null); run() }}>{label}</MenuItem>
  )
  const examples = ['month', 'bills', ...(canEdit ? ['coffee'] : [])].map((k) => t(`assistant.examples.${k}`))

  return (
    <Box sx={{ flex: 1, minHeight: 0, display: 'flex' }}>
      {wide && (
        <Box component="aside" sx={{ width: 264, flexShrink: 0, display: 'flex', flexDirection: 'column', minHeight: 0, borderRight: 1, borderColor: 'divider' }}>
          <Box sx={{ px: 3, pt: 4.5, pb: 2 }}>
            <Typography variant="h1" sx={{ mb: 2.5 }}>{t('nav.assistant')}</Typography>
            <Button fullWidth variant="outlined" onClick={() => open(null)}>{t('assistant.newChat')}</Button>
          </Box>
          <Box sx={{ flex: 1, minHeight: 0, overflowY: 'auto', px: 1.5 }}>{chatList}</Box>
          {showSwitch && (
            <Box sx={{ borderTop: 1, borderColor: 'divider', px: 3, py: 2 }}>
              <FormControlLabel label={t('assistant.autoSave')} sx={{ alignItems: 'flex-start', m: 0, gap: 1 }} control={
                <Switch size="small" checked={s.auto_save} onChange={(e) => saveSwitch(e.target.checked)} />} />
              <Typography variant="caption" color="textSecondary" component="div" sx={{ mt: 0.5 }}>{t('assistant.autoSaveHint')}</Typography>
            </Box>
          )}
        </Box>
      )}
      <Box sx={{ flex: 1, minWidth: 0, minHeight: 0, display: 'flex', flexDirection: 'column' }}>
        {!wide && (
          <Stack direction="row" sx={{ alignItems: 'center', gap: 1, px: 1, minHeight: 52, borderBottom: 1, borderColor: 'divider' }}>
            <IconButton aria-label={t('common.back')} onClick={() => navigate(`/books/${book.id}`)}><ArrowBackIcon fontSize="small" /></IconButton>
            {heading || <Typography variant="h2" sx={{ flex: 1 }}>{t('nav.assistant')}</Typography>}
            {actions}
          </Stack>
        )}
        {wide && current && (
          <Stack direction="row" sx={{ alignItems: 'center', gap: 1, px: 3, minHeight: 64, borderBottom: 1, borderColor: 'divider' }}>
            {heading}
            {actions}
          </Stack>
        )}
        <Box sx={{ flex: 1, minHeight: 0, overflowY: 'auto', display: 'flex', flexDirection: 'column' }}>
          <Stack spacing={2} useFlexGap sx={{ ...column, flex: 1, py: 3 }}>
            {notReady && (
              <Stack spacing={1} sx={{ alignItems: 'flex-start' }}>
                <Typography variant="h2">{t(`assistant.${notReady}Title`, { book: book.name })}</Typography>
                <Typography color="textSecondary">{t(notReady === 'key' && noProvider ? 'aiKey.noProvider' : `assistant.${notReady}Text`)}</Typography>
                {!(notReady === 'key' && noProvider) && <Button variant="contained" component={RouterLink} to={`/books/${book.id}/settings/${notReady === 'off' ? 'book/ai' : 'you/ai-apps'}`}>
                  {t(`assistant.${notReady}Action`)}
                </Button>}
              </Stack>
            )}
            {!notReady && !theirs && s && !s.on && <Alert severity="info">{t('errors.ai_off')}</Alert>}
            {!notReady && !theirs && s?.on && !s.key && <Alert severity="info">{t('errors.ai_no_key')}</Alert>}
            {chat.error ? <Alert severity="error">{errorText(chat.error)}</Alert> : null}
            {!notReady && !chatId && !shown && (
              <Box sx={{ my: 'auto' }}>
                <Typography variant="h1" sx={{ mb: 2 }}>{t('assistant.emptyTitle', { book: book.name })}</Typography>
                <Box sx={{ display: 'grid', gridTemplateColumns: { xs: '1fr', md: '1fr 1fr' }, gap: 1.5 }}>
                  {examples.map((example) => (
                    <Button key={example} variant="outlined" color="inherit" disabled={!canAsk}
                      sx={{ justifyContent: 'flex-start', textAlign: 'left', fontWeight: 400, py: 1.25, borderColor: 'divider', '&:last-of-type:nth-of-type(odd)': { gridColumn: '1 / -1' } }}
                      onClick={() => { setText(example); input.current?.focus() }}>
                      {example}
                    </Button>
                  ))}
                </Box>
              </Box>
            )}
            <Stack spacing={3} aria-live="polite">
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
            <div ref={end} />
          </Stack>
        </Box>
        <Box sx={{ ...column, flexShrink: 0, pb: 'calc(8px + env(safe-area-inset-bottom))' }}>
          {error ? <Alert severity="error" sx={{ mb: 1 }}>{errorText(error)}</Alert> : null}
          {lost && model && <Alert severity="info" sx={{ mb: 1 }}>{lost !== model.model ? t('assistant.modelGone', { old: lost, model: model.model })
            : t(model.own_key ? 'assistant.nowYourKey' : 'assistant.nowServerKey', { model: model.model })}</Alert>}
          {theirs && <Typography color="textSecondary" variant="body2" sx={{ py: 1 }}>{t('assistant.onlyAuthor', { name: theirs.author })}</Typography>}
          {!notReady && !theirs && !gone && !unknown && (
            <Box component="form" onSubmit={ask}>
              <Box sx={{ border: 1, borderColor: 'divider', borderRadius: 3, px: 1.75, pt: 1, pb: 0.75, '&:focus-within': { borderColor: 'primary.main' } }}>
                <InputBase fullWidth multiline maxRows={6} value={text} disabled={!canAsk} inputRef={input}
                  placeholder={t('assistant.ask')} slotProps={{ input: { 'aria-label': t('assistant.ask'), maxLength: 4000 } }}
                  onChange={(e) => setText(e.target.value)}
                  onKeyDown={(e) => {
                    if (e.key !== 'Enter' || e.shiftKey || e.nativeEvent.isComposing) return
                    e.preventDefault()
                    void ask()
                  }} />
                <Stack direction="row" sx={{ alignItems: 'center', justifyContent: 'flex-end', gap: 1 }}>
                  {model && s && <ModelMenu models={s.models} value={model} fallback={s.default} limit={s.monthly_limit}
                    keysTo={`/books/${book.id}/settings/you/ai-apps`} onPick={(m) => { setPick({ chat: chatId, model: m }); setDrop(null) }} />}
                  <IconButton type="submit" aria-label={t('assistant.send')} disabled={!canAsk || !text.trim() || !!live}
                    sx={{ bgcolor: 'primary.main', color: 'primary.contrastText', '&:hover': { bgcolor: 'primary.dark' },
                      '&.Mui-disabled': { bgcolor: 'action.disabledBackground' } }}>
                    <ArrowUpwardIcon fontSize="small" />
                  </IconButton>
                </Stack>
              </Box>
              <Stack direction="row" sx={{ justifyContent: 'space-between', gap: 2, mt: 0.75 }}>
                <Typography variant="caption" color="textSecondary">{t('assistant.disclaimer')}</Typography>
                {s && model && !model.own_key && (
                  <Typography variant="caption" color="textSecondary" sx={{ whiteSpace: 'nowrap' }}>
                    {t(wide ? 'assistant.used' : 'assistant.usedShort', { used: s.questions_used, limit: s.monthly_limit })}
                  </Typography>
                )}
              </Stack>
            </Box>
          )}
        </Box>
      </Box>
      <Drawer anchor="bottom" open={!wide && list} onClose={() => setList(false)}
        slotProps={{ paper: { sx: { borderTopLeftRadius: 16, borderTopRightRadius: 16, maxHeight: '70dvh', p: 1, pb: 'env(safe-area-inset-bottom)' } } }}>
        {chatList}
      </Drawer>
      <Menu anchorEl={menu} open={!!menu} onClose={() => setMenu(null)}>
        {!wide && item(t('assistant.chats'), () => setList(true))}
        {!wide && item(t('assistant.newChat'), () => open(null))}
        {!wide && item(t(hidden ? 'common.showAmounts' : 'common.hideAmounts'), toggleAmounts)}
        {!wide && showSwitch && (
          <MenuItem role="menuitemcheckbox" aria-checked={s.auto_save} onClick={() => void saveSwitch(!s.auto_save)} sx={{ gap: 2, whiteSpace: 'normal', maxWidth: 320 }}>
            <Box>
              {t('assistant.autoSave')}
              <Typography variant="caption" color="textSecondary" component="div">{t('assistant.autoSaveHint')}</Typography>
            </Box>
            <Switch size="small" checked={s.auto_save} tabIndex={-1} slotProps={{ input: { 'aria-hidden': true } }} />
          </MenuItem>
        )}
        {current?.mine && [
          current.shared
            ? item(t('assistant.stopSharing'), () => void act(() => send('PUT', `${url}/chats/${current.id}/shared`, { on: false })))
            : item(t('assistant.share'), () => setDialog('share')),
          item(t('assistant.rename'), () => setDialog('rename')),
          item(t('assistant.delete'), () => setDialog('delete'), 'error.main'),
        ]}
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
    </Box>
  )
}
