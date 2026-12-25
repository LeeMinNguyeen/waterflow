# CLAUDE.md: waterflow (monorepo)

Waterflow, a spending tracker people run themselves (self-hosted only): `backend/` (FastAPI API, daily jobs,
migrations, tests) and `web/` (React web app), built into one Docker image on the operator's machine and run with `docker-compose.yml`. No
published images: a release is a version tag.
`mobile/` (Expo) comes later. Public repo, AGPL-3.0.

The public documentation (install, operating a server, how it works, the API, contributing) is on the website at
https://waterflow-app.net/docs/, source `waterflow-landing/src/content/docs/`. A change here that alters
documented behaviour (a route, setting, error code, setup step, command) comes with a docs PR there, linked both
ways. The README is a short quickstart pointing to it; don't grow it back into a guide. Documentation is
English only (Vietnamese is for the UI). The
team's decisions are in the private waterflow-docs. Workspace-wide rules: `~/projects/waterflow/CLAUDE.md`. Repo-part
rules: `backend/CLAUDE.md`, `web/CLAUDE.md`.

## Layout

```
Dockerfile           one image: builds web/, then the API serving it, the jobs, the migrations
docker-compose.yml   what operators run: secrets (first start), db (Postgres 17), waterflow, caddy (profile https),
                     updater (profile updater: git pull + rebuild)
VERSION              this checkout's version; bumped in the release PR, the release workflow tags it
docker-compose.dev.yml  development only: publishes the database for backend/scripts/dev.sh
scripts/move-to-waterflow.sh  once, on a compose server from before the rename (MSaving): moves the msaving
                     project's volumes to the waterflow ones
.env.example         every optional setting
backend/             see backend/CLAUDE.md
web/                 see web/CLAUDE.md
.github/workflows/   ci.yml (backend tests, web lint/test/build, image build), release.yml (run by hand on main: tag and GitHub release)
.github/CODEOWNERS   the high-risk paths (Risk and review)
```

## Commands

```bash
docker compose up -d --build            # the whole stack from this checkout, http://localhost:8080
docker compose logs waterflow           # the setup code on a fresh database
docker compose down -v                  # stop and DELETE the local database, secrets and backups
```

Faster loops: `backend/CLAUDE.md` (pytest, uvicorn --reload) and `web/CLAUDE.md` (Vite, proxied to the API).

Claude Code cloud sessions set themselves up when they start (`.claude/hooks/session-start.sh`, no Docker). If
`/opt/waterflow-dev` is missing later, run `scripts/cloud/setup.sh`.

```bash
scripts/cloud/setup.sh                  # what the hook runs: Python 3.14, PostgreSQL 17, web/dist
scripts/cloud/test.sh                   # the backend suite on four throwaway clusters (or any pytest arguments)
scripts/cloud/app.sh start              # port 8000, with test data; app.sh stop, app.sh reset
node scripts/cloud/browser-check.mjs    # sign-in and screenshots: 1280 and 390, light and dark, en and vi
scripts/cloud/llm.sh start              # optional local model for AI provider checks
```

The workspace rules, the agents and the seeded test data come from the private waterflow-docs. After adding it (and
waterflow-landing) to a session, run `scripts/cloud/setup.sh` and read `../CLAUDE.md`.

## Rules

- **Operators run this, not us.** Anything that needs a manual step, an account somewhere, or reading our docs
  is a bug in the setup. `git clone` and `docker compose up -d --build` must stay the whole install.
- **One image, one compose file.** New services need a strong reason. Settings are optional with safe defaults,
  listed in `.env.example` and the docs' Settings page.
- **The API only adds within `/v1`.** Mobile apps in the stores will talk to servers several versions apart;
  `/v1/instance` reports `api_version` and `server_version`.
- **No URL in code.** A server is whatever address it's reached at; clients use their own origin or the address
  the user gave.
- **Security is a hard requirement:** least-privilege database logins (the API never gets the owner's password),
  RLS, hashed passwords and tokens, rate limits, strict CSP, no third-party scripts, no tracking.

## Risk and review

A change's risk is set by what it touches, not by who wrote it.

| Risk | What it touches | Before it merges into `dev` |
|---|---|---|
| Low | Docs, string files, tests only, styling with no logic change, CLAUDE.md files | CI passes |
| Medium | Everything else: features and fixes in `web/` and the API routes | CI passes, and a review in a fresh context with every Important finding fixed or answered in the PR |
| High | The paths in `.github/CODEOWNERS` (migrations, sign-in, sessions, two-step codes, invites and resets, money parsing, backup, restore, purge and account deletion, updates, the image, compose and CI); anything else that changes how money is stored, signed or summed; a change to an existing `/v1` route | A code and security review in a fresh context, and again after each fix (three rounds at most); the PR says how to revert it |

Who reviews: a fresh-context reviewer on a cheaper model for medium changes and for the second and third rounds of
any change, which check a fix; the strongest model for the first round of a high-risk one, code and security in
one pass. `/code-review` and `/security-review` do the same for a contributor without that setup.

No PR needs the project owner's approval to merge into `dev`. The release PR (`dev` into `main`) lists the high-risk
PRs it carries, for the project owner to read before merging; only the project owner merges into `main`.

Keep a PR under about 400 changed lines, tests not counted: split bigger work by layer into PRs merged one after
another, never stacked.

### Review rules (for /code-review and any reviewer)

- Important means: breaks behaviour, loses or corrupts money data, shows one user's data to another, or blocks an
  upgrade. Style and naming are Nit at most; report at most three Nits.
- Don't report what CI checks: lint, types, formatting, string-key parity.
- Every finding cites `file:line` in the source, not a guess from a name.
- Always check: money stays integer minor units and keeps its sign; a new route has a test where another user gets
  404 or 403; a migration adds RLS, policies and grants in the same file and never edits a released one; `/v1`
  changes are additive; no URL in code; comments follow Code comments below.
- A bug the PR didn't introduce becomes a new issue, not a fix in this PR.
- Start the summary with the number of Important findings, and say plainly when there's nothing to fix.
- After three review-and-fix rounds, stop and report instead of fixing again. `ultra` only when the project owner
  asks.

## Order of work for a new feature

1. System design and plan, filed as a GitHub issue, listing the choices the project owner has to make. Wait for them.
2. UI design, drawn and approved by the project owner before a screen is coded.
3. Implementation.

Every new feature is also assessed for whether the AI (the Assistant and MCP) should be able to use it. When it needs a
tool for that, file an issue for the tool.

## How code is written

Efficiency comes before readability: less code, fewer steps and faster code, with fewer comments and helpers that
exist only for readers. The project owner still reviews the code and asks about what is unclear.

Exception: sign-in, AI keys, money calculations and database changes stay easy to read.

This covers how code is written. Every rule on tests, security and review stays as it is.

## Code comments

As few as possible. Claude Code adds far too many by default, in every language, and keeps doing it after being
told to stop: this section overrides that habit.

- **Default to none.** A comment is only for what the code can't say: why something non-obvious is done, a
  constraint from outside (a Postgres or library quirk, a security reason, a source's terms), or a trap.
- **Never restate the code:** what the next line does, a section label (`# ---- profile`), a type, unit or default
  the code already shows.
- **Never narrate history or the conversation:** no "now", "new", "no longer", "fixed", "as asked", "the owner
  decided", review notes, issue or milestone numbers, or your own reasoning. That goes in the commit message and
  the PR.
- **Docstrings** only for a contract the signature can't show (what None means, what it raises, an order), in one
  line where possible.
- **Don't touch comments in code you aren't otherwise changing**, and never edit a released migration for its
  comments.
- **Before you finish, read your diff and delete every comment that breaks these rules.** When in doubt, delete it.

Keep: tool directives (`noqa`, `oxlint-disable`, `eslint-disable`, `type: ignore`, shebangs), the operator notes in
`.env.example`, `docker-compose.yml` and the `Dockerfile`, the usage text in `backend/app/admin.py`, and the restore
steps in `backend/app/jobs/backup.py`'s docstring (the tests run them).

## Branches and releases

Feature branches from `dev`; `dev` and `main` are protected (PR with passing CI). A release: a PR into `main`
that bumps `VERSION`, then Actions -> Release -> Run workflow on `main`, which tags `vX.Y.Z` and makes the GitHub
release (servers check it for updates; operators `git pull`). Never push tags from a laptop.

A fix for data that a release gets wrong (a balance, a lost backup) doesn't wait behind `dev`: branch from `main`,
PR into `main` with the `VERSION` bump, release, then PR `main` back into `dev`.
