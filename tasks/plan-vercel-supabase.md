# Plan: move hosting from Replit to Vercel, and data and login to Supabase

Status (18 Dec 2026): code done and tested (not committed). Supabase project created and set up. Vercel project and the steps below are the user's.

## Why

The Replit account is out of credit. Vercel hosts the app. Supabase keeps the accounts
database, the login and the shared data snapshots.

## Target design

| Part | Before (Replit) | After |
|---|---|---|
| Web app | One long-running uvicorn process | One Vercel Python function (`app.py`, FastAPI) |
| Accounts database | Replit Postgres or the SQLite file | Supabase Postgres through the transaction pooler (port 6543) |
| Login | Replit OIDC (`REPL_ID`) | Supabase Auth, Google provider, server-side PKCE |
| Shared snapshots | Replit App Storage | Supabase Storage, a private bucket |
| Daily jobs | apscheduler in the web process | Vercel Cron: `GET /api/cron/daily` once a day |
| Refresh state ("1 per 10 min") | Process memory | A Postgres row when `DATABASE_URL` is set |
| Signals page pipeline | Every 15 min in the web process | Not run on Vercel. The page shows the snapshot in `frontend/data.js`. |

## Risks and the fix for each

| # | Risk | Fix | Check |
|---|---|---|---|
| 1 | Free Supabase project pauses after a quiet week | The daily cron runs a query | Cron log shows a success each day |
| 2 | Supabase Data API can read tables in `public` | RLS on, no policies, privileges revoked from `anon` and `authenticated` | Advisors; a read with the publishable key fails |
| 3 | Serverless connections | Pooler port 6543, `prepare_threshold=None`, one connection reused per process | Postgres test; no connection errors in logs |
| 4 | Login rewrite | Server-side PKCE against Supabase Auth. Our signed cookie stays the session. | Tests for good login, bad code, missing cookie |
| 5 | Old Replit accounts | Not moved (no real users). Start fresh. | - |
| 6 | Privacy notice names Replit | Name Supabase (Singapore) and Vercel | Read the page |
| 7 | Postgres path less tested | Run the Postgres tests with `TEST_DATABASE_URL` | Tests pass |
| 8 | Function size (354 MB installed) | Runtime packages only; `excludeFiles` | Build output size |
| 9 | In-memory refresh gap per instance | Postgres row with an atomic update | Test |
| 10 | Disk resets | Snapshots go to Supabase Storage | Test with a fake HTTP server |
| 11 | `replit-object-storage` does not install on new Python | Removed from requirements | Install works |

## Steps

1. Code (Claude): requirements split, `app.py` + `vercel.json`, Postgres changes, refresh state,
   `SupabaseStore`, Supabase login, cron endpoint, privacy notice, docs, tests.
2. Supabase project (user): create it in Singapore, enable Google, give the keys to Vercel.
3. Database (Claude, Supabase tools): tables, RLS, revoke, storage bucket, advisors.
4. Push the branch (user says yes), then the Vercel project (Claude, Vercel tools, or user).
5. Environment variables in Vercel (user; secrets never go in chat or git).
6. Deploy and check (Claude): pages, login, profile save, cron, refresh.

## Environment variables on Vercel

| Name | Secret? | Value |
|---|---|---|
| `DATABASE_URL` | Yes | Supabase pooler string, port 6543 |
| `SESSION_SECRET` | Yes | 40+ random characters |
| `SUPABASE_URL` | No | `https://<ref>.supabase.co` |
| `SUPABASE_PUBLISHABLE_KEY` | No | `sb_publishable_...` |
| `SUPABASE_SECRET_KEY` | Yes | `sb_secret_...` (storage only, server side) |
| `CRON_SECRET` | Yes | 16+ random characters (Vercel sends it to the cron route) |
| `PUBLIC_BASE_URL` | No | `https://<project>.vercel.app` |
| `VERITY_STORE` | No | `supabase` |
| `TRENDSIGNAL_DB` | No | `/tmp/trendsignal.db` |
| `ANTHROPIC_API_KEY` | Yes | Optional, for the AI features |
| `KD_API_KEY` | Yes | Optional, KrackedDevs labels in the daily refresh |
| `GITHUB_TOKEN` | Yes | Optional, read-only, public repo reviews |
| `GOOGLE_CLIENT_ID` | No | Optional, Google Tasks export |

## Done by Claude

| Item | Result |
|---|---|
| Supabase project | `varity`, ref `vcltiwolnsxihyzdnnvi`, Singapore, free plan, org "For Claude Access" |
| `SUPABASE_URL` | `https://vcltiwolnsxihyzdnnvi.supabase.co` |
| `SUPABASE_PUBLISHABLE_KEY` | `sb_publishable_IF4DJGZbRKy_F5ieZooUdw_jEatC8U8` (public by design) |
| Tables | 8 tables, RLS on, no rights for `anon` and `authenticated` (checked) |
| Bucket | `verity-snapshots`, private |
| Vercel project | Not created: 403 for this login in team "AllIn" |

## User steps

### Step 1. Say "push" in the chat
Claude commits and pushes the branch `claude/serene-johnson-b33hat`. Later, a pull request into `main` makes it the live version.

### Step 2. Make 2 random secrets
Run this twice on your computer. Keep the outputs private.

    python -c "import secrets; print(secrets.token_urlsafe(48))"

The first is `SESSION_SECRET`, the second is `CRON_SECRET`.

### Step 3. Supabase: database password and keys
1. Open https://supabase.com/dashboard and select the project `varity`.
2. Project Settings -> Database -> Reset database password. Save the new password.
3. Click "Connect" at the top. Choose "Transaction pooler". Copy the URI (port 6543).
   Replace `[YOUR-PASSWORD]` with the password. This is `DATABASE_URL`.
4. Project Settings -> API Keys -> Secret keys. Create or copy a key (`sb_secret_...`). This is `SUPABASE_SECRET_KEY`.

### Step 4. Google sign-in
1. Open https://console.cloud.google.com -> APIs & Services.
2. OAuth consent screen: type External, app name Varity, your support email. Save.
3. Credentials -> Create credentials -> OAuth client ID -> Web application.
4. Authorized redirect URI: `https://vcltiwolnsxihyzdnnvi.supabase.co/auth/v1/callback`. Create.
5. Copy the Client ID and the Client secret.
6. In Supabase: Authentication -> Sign In / Providers -> Google. Turn it on, paste both values, Save.

### Step 5. Vercel project
1. Open https://vercel.com/new. Pick the team where you may create projects (or your personal account).
2. Import `TayEeZhan/varity`. If it is not listed, click "Adjust GitHub App Permissions". The repo owner (TayEeZhan) may need to allow it.
3. Keep Root Directory `./`. Vercel finds FastAPI in `app.py`.
4. Open "Environment Variables" and add the table above. Use the secret values from steps 2 and 3.
   Set `PUBLIC_BASE_URL` after the first deploy, when you know the address.
5. Click Deploy.

### Step 6. Connect the address
1. Copy the Vercel address, for example `https://varity.vercel.app`.
2. Vercel -> Settings -> Environment Variables: set `PUBLIC_BASE_URL` to it. Redeploy.
3. Supabase -> Authentication -> URL Configuration:
   - Site URL: the Vercel address.
   - Redirect URLs: add `https://<your address>/api/callback`.
4. Tell Claude the address. Claude checks the pages, the logs, the cron and sign-in.
