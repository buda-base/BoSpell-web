# TiSpell frontend (v2)

React + Vite single-page app for the TiSpell review platform. This is the
**TICKET 08** skeleton: a thin end-to-end slice that proves the React frontend
and the FastAPI backend connect. It logs a user in and shows who they are by
calling the backend's `GET /api/me`. The review flow, homepage/pool and admin
actions are later tickets — those screens exist here only as stubs.

## Prerequisites

- Node 18+ (developed on Node 26) and npm.
- The FastAPI backend from the `tispell/` package running alongside it.

## Run it

**1. Start the backend** (from the repo root, in its own terminal):

```bash
DATABASE_URL=postgresql://tispell:tispell@127.0.0.1:5433/tispell \
  uvicorn tispell.app:app --reload --port 8000
```

The backend needs a reachable Postgres (`DATABASE_URL`). Auth0 stays off unless
`AUTH0_DOMAIN` / `AUTH0_CLIENT_ID` / `AUTH0_CLIENT_SECRET` are all set, so local
dev uses the dev-login fallback (see below).

**2. Start the frontend** (from `frontend/`):

```bash
npm install
npm run dev
```

Open http://localhost:5173. The Vite dev server proxies `/api`, `/login`,
`/logout`, `/callback` and `/health` to the backend at
`http://localhost:8000` (override with `VITE_BACKEND_ORIGIN`). Because requests
are same-origin through the proxy, the Auth0 session cookie works with no CORS
setup. See `.env.example`.

**Build:**

```bash
npm run build      # outputs to dist/
npm run preview    # serve the production build
```

## How login works

There is **no SPA Auth0 integration**. The frontend relies entirely on the
backend's identity seam (`tispell.app.get_current_user`) and calls `GET /api/me`,
which returns `{ id, email, role, is_admin, reliability_score, auth0_enabled }`.

- **Auth0 mode** (backend has Auth0 configured): `/api/me` returns `401` when not
  signed in. The Login screen shows a button that hands the browser to the
  backend's server-side `/login` route; the session cookie then identifies the
  user. (The backend's `/login` + `/callback` OAuth routes are a later ticket;
  the frontend is already wired to defer to them.)
- **Dev mode** (no Auth0 configured): the backend reads identity from the
  `X-Dev-User-Email` header. "Logging in" means choosing an email on the Login
  screen; it is stored in `localStorage` and sent on every request. Emails in
  the backend's `TISPELL_ADMIN_EMAILS` get the `admin` role.

In both modes, having no identity yet routes you to `/login`.

## Structure

```
src/
  api/client.js          shared API client (getMe, login/logout URLs, dev header)
  auth/AuthContext.jsx   auth state; wraps /api/me, dev-login + Auth0 handoff
  components/
    Login.jsx            WORKING — Auth0 button or dev-email form
    Home.jsx             WORKING — displays current user + role, logout
    ReviewScreen.jsx     STUB — later ticket
    AdminPanel.jsx       STUB — later ticket (route is admin-gated)
  App.jsx                routing + auth gate (anonymous -> /login)
```

## Smoke check

An automated component test covers acceptance criterion 5 (API client mocked, no
backend needed):

```bash
npm test
```

It asserts that (1) a logged-in user's email and role render, and (2) an
anonymous visitor is routed to the login screen (both dev mode and an Auth0-mode
`401`).

### Manual check

With the backend running in dev mode:

1. `npm run dev`, open http://localhost:5173 → you land on the Login screen.
2. Enter an email (e.g. `dev@local`) and continue → Home shows your email and
   role from `GET /api/me`.
3. To see the `admin` role, start the backend with
   `TISPELL_ADMIN_EMAILS=you@example.com` and log in as that email.
4. Click **Log out** → back to the Login screen.
