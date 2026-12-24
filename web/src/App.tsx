import Alert from '@mui/material/Alert'
import Box from '@mui/material/Box'
import CircularProgress from '@mui/material/CircularProgress'
import { lazy, Suspense, useEffect, type ReactNode } from 'react'
import { createBrowserRouter, Navigate, Outlet, RouterProvider, useParams } from 'react-router'
import { useSession } from './auth/useSession'
import { Crashed } from './components/Crashed'
import { useErrorText } from './components/errors'
import { IdleSignOut } from './components/IdleSignOut'
import { ScreenFailed } from './components/ScreenFailed'
import { Shell } from './components/Shell'
import { UpdatingNotice } from './components/UpdatingNotice'
import { applyAccountLanguage } from './i18n'
import { lazyScreen, loadOrReload } from './lib/lazyScreen'
import { useBooks, useInstance, useMe } from './lib/queries'
import { useUpdating } from './lib/updating'
import { AccountClosing } from './pages/AccountClosing'
import { Accounts } from './pages/Accounts'
import { People } from './pages/People'
import { Categories } from './pages/Categories'
import { CreateBook } from './pages/CreateBook'
import { Dashboard } from './pages/Dashboard'
import { Transactions } from './pages/Transactions'

const Assistant = lazy(() => loadOrReload(async () => ({ default: (await import('./pages/Assistant')).Assistant })))
const Connect = lazyScreen(async () => (await import('./pages/Connect')).Connect)
const AiApps = lazyScreen(async () => (await import('./pages/AiApps')).AiApps)
const Admin = lazyScreen(async () => (await import('./pages/Admin')).Admin)
const BookSettings = lazy(() => loadOrReload(async () => ({ default: (await import('./pages/BookSettings')).BookSettings })))
const Join = lazyScreen(async () => (await import('./pages/Join')).Join)
const Profile = lazyScreen(async () => (await import('./pages/Profile')).Profile)
const Recurring = lazy(() => loadOrReload(async () => ({ default: (await import('./pages/Recurring')).Recurring })))
const Reset = lazyScreen(async () => (await import('./pages/Join')).Reset)
const Setup = lazyScreen(async () => (await import('./pages/Join')).Setup)
const SignIn = lazyScreen(async () => (await import('./pages/SignIn')).SignIn)

function Loading() {
  return (
    <Box sx={{ display: 'grid', placeItems: 'center', minHeight: '50dvh' }}>
      <CircularProgress />
    </Box>
  )
}

// Only when there's nothing to show yet: a refresh that fails later keeps the
// page as it was (the server may be restarting, and every query retries).
function Failed({ error }: { error: unknown }) {
  const errorText = useErrorText()
  const updating = useUpdating()
  return (
    <Box sx={{ p: 2 }}>
      {updating ? <UpdatingNotice /> : <Alert severity="error">{errorText(error)}</Alert>}
    </Box>
  )
}

// Signed in, with an open account. Otherwise sign-in, or the closing screen.
function RequireAccount() {
  const signedIn = useSession()
  const me = useMe(signedIn)
  const language = me.data?.profile.language
  useEffect(() => {
    if (language) applyAccountLanguage(language)
  }, [language])

  if (!signedIn) return <Navigate to="/sign-in" replace />
  if (me.isPending) return <Loading />
  if (!me.data) return <Failed error={me.error} />
  const profile = me.data.profile
  return (
    <>
      <IdleSignOut minutes={profile.idle_sign_out_minutes} />
      {profile.deletion_requested_at ? <AccountClosing requestedAt={profile.deletion_requested_at} /> : <Outlet />}
    </>
  )
}

// "/" goes to the first open book, or to Create a book when there's none.
function Home() {
  const books = useBooks()
  if (books.isPending) return <Loading />
  if (!books.data) return <Failed error={books.error} />
  const first = books.data.find((b) => !b.archived_at) ?? books.data[0]
  return <Navigate to={first ? `/books/${first.id}` : '/books/new'} replace />
}

type Page = 'dashboard' | 'transactions' | 'recurring' | 'accounts' | 'people' | 'categories' | 'assistant' | 'settings' | 'profile' | 'ai-apps' | 'admin'

function InBook({ page }: { page: Page }) {
  const { bookId } = useParams()
  const books = useBooks()
  if (books.isPending) return <Loading />
  if (!books.data) return <Failed error={books.error} />
  const book = books.data.find((b) => b.id === bookId)
  if (!book) return <Navigate to="/" replace />
  const pages: Record<Page, ReactNode> = {
    dashboard: <Dashboard book={book} />,
    transactions: <Transactions book={book} />,
    recurring: <Recurring book={book} />,
    accounts: <Accounts book={book} />,
    people: <People book={book} />,
    categories: <Categories book={book} />,
    assistant: <Assistant key={book.id} book={book} />,
    settings: <BookSettings key={book.id} book={book} />,
    profile: <Profile />,
    'ai-apps': <AiApps />,
    admin: <Admin />,
  }
  const content = pages[page]
  return (
    <Shell book={book}>
      <ScreenFailed key={`${book.id}:${page}`}>
        <Suspense fallback={<Loading />}>{content}</Suspense>
      </ScreenFailed>
    </Shell>
  )
}

// Screens for people not signed in. A server with no admin yet shows only setup.
function PublicOnly({ page }: { page: 'sign-in' | 'join' | 'reset' }) {
  const signedIn = useSession()
  const instance = useInstance()
  if (signedIn && page !== 'reset') return <Navigate to="/" replace />
  if (instance.isPending) return <Loading />
  if (!instance.data) return <Failed error={instance.error} />
  const screen = instance.data.setup_needed ? <Setup /> : { 'sign-in': <SignIn />, join: <Join />, reset: <Reset /> }[page]
  return (
    <ScreenFailed key={page}>
      <Suspense fallback={<Loading />}>{screen}</Suspense>
    </ScreenFailed>
  )
}

// An AI app sends the user here with its request in the address, which signing in has to keep.
function ConnectGate() {
  return useSession() ? <RequireAccount /> : <PublicOnly page="sign-in" />
}

const routes = [
  { path: '/sign-in', element: <PublicOnly page="sign-in" /> },
  { path: '/join', element: <PublicOnly page="join" /> },
  { path: '/reset', element: <PublicOnly page="reset" /> },
  { element: <ConnectGate />, children: [{ path: '/connect', element: <Suspense fallback={<Loading />}><Connect /></Suspense> }] },
  {
    element: <RequireAccount />,
    children: [
      { path: '/', element: <Home /> },
      { path: '/books/new', element: <CreateBook /> },
      { path: '/books/:bookId', element: <InBook page="dashboard" /> },
      { path: '/books/:bookId/transactions', element: <InBook page="transactions" /> },
      { path: '/books/:bookId/recurring', element: <InBook page="recurring" /> },
      { path: '/books/:bookId/accounts', element: <InBook page="accounts" /> },
      { path: '/books/:bookId/people', element: <InBook page="people" /> },
      { path: '/books/:bookId/categories', element: <InBook page="categories" /> },
      { path: '/books/:bookId/assistant', element: <InBook page="assistant" /> },
      { path: '/books/:bookId/profile', element: <InBook page="profile" /> },
      { path: '/books/:bookId/ai-apps', element: <InBook page="ai-apps" /> },
      { path: '/books/:bookId/settings', element: <InBook page="settings" /> },
      { path: '/books/:bookId/admin', element: <InBook page="admin" /> },
      { path: '*', element: <Navigate to="/" replace /> },
    ],
  },
]

const router = createBrowserRouter([{ errorElement: <Crashed />, children: routes }])

export default function App() {
  return <RouterProvider router={router} />
}
