# CLAUDE.md: web

The React web app for Waterflow, served by the server itself (same origin as the API). Monorepo rules:
`../CLAUDE.md`. Workspace rules: `~/projects/waterflow/CLAUDE.md`. How it works: the public docs
(https://waterflow-app.net/docs/); decisions and the screens: the private waterflow-docs (MVP scope).

## Stack

React, Vite, TypeScript, TanStack Query, React Router, i18next (react-i18next), Material UI (light, dark or the
device's setting, each user's choice kept per browser: `components/AppTheme.tsx`), Vitest (with jest-dom matchers and Testing Library), oxlint. npm, Node 22.
Not decided yet (pick a default, label it, record it in waterflow-docs Decisions): form library (plain controlled inputs
and FormData so far).

## Layout and commands

```
src/
  config.ts          build-time settings, all optional: the mobile app's store links
  auth/              session.ts (the token, in localStorage), useSession, signOut, forms (new-account form, signed-in submit),
                     rememberedDevice.ts (per username, the token that skips the two-factor code)
  lib/api.ts         fetch wrapper (bearer token, ApiError with the API's code; a 401 not_signed_in forgets the token) and types
  lib/queries.ts     TanStack Query hooks and keys (useInstance, useMe, ...)
  lib/money.ts       format and parse amounts in minor units by language, no floats
  components/        Shell (sidebar, book switcher, admin link), AccountForm (fields before sign-in), AppTheme,
                     DateField and TimeField, pickers, errors
  i18n/              en.json (default), vi.json, i18next setup; strings.test.ts checks the keys match
  test/              setup (cleanup after each test, 5 s for findBy), fakeApi (answers fetch from a table, records calls),
                     render (the app's providers; desktop() for the sidebar layout)
  pages/             one file per screen; App.tsx routes (sign-in, join, reset, setup when the server has no admin)
```

```bash
npm install
npm run dev                    # http://localhost:5173, /v1 proxied to the API on 127.0.0.1:8000 (backend/scripts/dev.sh)
WATERFLOW_API=http://127.0.0.1:8080 npm run dev     # or against the compose stack
npm run lint && npm test && npm run build
```

## Screens

Before sign-in: Sign in, Join (two steps: the invite code from `/join?code=` and the language, then the account),
Reset password (`/reset?token=`), Set up this server (only while the server has no admin); sign-in, setup and reset
have the language button at the window's top right (`PublicPage`), Join its own dropdown. Signed in: Create a book,
Dashboard, Add/edit transaction, Transactions, Accounts (with people), Categories and budgets, Settings, Account
closing. Settings (`pages/Settings.tsx`) is one menu: You (profile and appearance; password, two-step and signed-in
devices; AI key and apps; your data and deleting the account), the open book (general and delete; members; calendar;
AI access) and, for the admin, Server (name, sign-up and updates; invites and accounts; daily jobs, backups and
restore; AI providers; usage).
Phones show the menu, then one page each; a desktop keeps the menu beside the page. Someone with no book reaches the
You and Server pages at `/settings`. Desktop first; phones get a working layout
until the mobile app ships.

## Rules

- **Same origin.** The server serves this app; API calls go to `/v1` on the same address. Never hardcode a
  domain. Invite and reset links are built from `window.location.origin`.
- **Never call the database.** Everything goes through the API with the session token.
- **Money:** integers in minor units from the API; `Intl.NumberFormat` in the user's locale (`1.250.000 ₫` in
  Vietnamese, `1,250,000 ₫` in English). Amount fields parse by the same locale and the currency's decimals.
- **Languages:** English default, Vietnamese second. One string file per language, same keys (the tests fail
  otherwise). API error codes are translated under `errors.*`. User-typed text is never translated. Two languages
  (`i18n/index.ts`): the screens before sign-in use this browser's sign-in language (`setSignInLanguage`, from the
  `LanguageMenu` button or Join's dropdown), English when none; once signed in, the account's language
  (`applyAccountLanguage`, kept only while the session is), and ending the session goes back to the sign-in
  language. Each language is shown in its own name.
- **Concurrency:** send the `version` you loaded; on 409, reload and tell the user. Generate a transaction's id
  when the user taps Save and reuse it on retry.
- **Freshness:** refetch on window focus and about every minute. Inside a book, `useBookChanges` (in the Shell) polls
  `GET /v1/books/{id}/changes` every 5 seconds while the tab is visible and refetches the book when its marker moves,
  so other members' changes show within seconds; the refresh button does the same at once. The app's own refetches
  (`useInvalidateBook`, Refresh) note the marker first, so the poll doesn't fetch the same change again.
- **Security:** the server sends a strict CSP (scripts `'self'` only; `style-src 'unsafe-inline'` for MUI's
  Emotion; QR codes are `data:` images from the API). No third-party scripts, fonts or analytics. Nothing in
  localStorage but the session token, the language and appearance choices, whether amounts are hidden, and
  remembered-device tokens.
- **Menus (⋮) are words only,** no icons: an icon takes room a phone doesn't have.
- **The look** (the minimal design): colours, type and component defaults in `theme.ts`, Inter bundled
  (`@fontsource-variable/inter`, no font from elsewhere). Amounts on screen go through `components/Money`: red below
  zero, green for money coming in, plain for transfers and balances, signs kept (`quiet` in a caption). An amount
  inside a translated sentence ("You owe {{amount}}") stays text: the sentence says what it is. A category's colour
  on its dot and its bars; a budget past its limit red with "over". Sections are separated by space and a hairline
  (`components/Page`), not cards; at most one filled blue button per screen. The desktop sidebar shows each page's
  icon next to its name.
- **Layout rules** (each one a bug found on the dev server):
  - Controls on one row are one height, 36 px: search fields, filter chips, selects, buttons. A new control on a row
    with others matches them.
  - Sections of different heights never share a grid row: a short one gets stretched to its neighbour's height and
    leaves a gap. Put each column's sections in their own `Stack` (with `divider={<Divider />}` between them), as the
    Overview does.
  - A bottom sheet or menu opened from a full-screen dialog sits above it: MUI's temporary `Drawer` (z-index 1200) is
    below `Dialog` (1300), so give it `zIndex: modal + 1` (`components/PhoneForm.tsx`'s `Sheet`).
  - A screen change is done when it's been looked at in a browser, at 1280 and 390 px, light and dark, in both
    languages, next to the design: jsdom lays nothing out, so tests can't see gaps, misalignment or wrong colours.
    Where the tests can, pin the computed style (`toHaveStyle`), as the colour and chip-height tests do.
- **From the old app** (waterflow-docs, The old app, private): accounts left out of net worth are greyed out but
  clickable; category colours from a preset grid; "Add starter categories" on by default; the category picker
  on a transfer lists only transfer categories.

## Gotchas

- i18next's `<Trans>` drops tags named like HTML void elements (`<link>`, `<br>`, `<img>`...): use names like `<policy>`.
- Queries that need a session pass `enabled`; the cache is cleared on sign-out (`main.tsx`).
- MUI 9's `Typography` takes its `color` prop by name (`textSecondary`, `textDisabled`, `error`), not as a palette path:
  `color="text.secondary"` is silently ignored. A path works in `sx` (`sx={{ color: 'text.secondary' }}`).
- Fast refresh: files under `pages/` and `components/` export components only; shared functions go in `auth/` or `lib/`.
- jsdom can't stand in for a browser everywhere: it lays nothing out, and MUI X's date field behaves differently
  there. Test such logic directly (`lib/dates.ts`) and check the screen in Chromium (Playwright).
- A component test per screen change: `*.test.tsx` beside the file, with `renderApp` and `fakeApi`.
