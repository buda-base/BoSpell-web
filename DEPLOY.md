# Deploying BoSpell-web on Render

BoSpell-web is three pieces on Render, all described in `render.yaml`:

| Piece | Render name | What it is |
|---|---|---|
| Database | `bospell-db` | Postgres |
| Backend | `bospell-api` | FastAPI (`tispell/`) |
| Frontend | `bospell-web` | React static site (`frontend/`) |

The spell-check model is not on Render. It runs on Modal (see `MODAL.md`), and
the backend calls it over the web.

## 1. What you need first

- A Render account (or team) to host it.
- Access to this repo from that Render account (GitHub connected to Render).
- An Auth0 tenant for the login.
- The Modal model's address and key:
  - `TISPELL_MODAL_URL`: the address Modal printed on deploy, like
    `https://<workspace>--tispell-byt5-spellchecker-web.us-east.modal.run/`
  - `TISPELL_MODAL_TOKEN`: the value stored in the Modal secret `tispell-api`.

## 2. Auth0

1. In Auth0, create an application of type **Regular Web Application**.
2. Copy its **Domain**, **Client ID** and **Client Secret**.
3. In its settings, use your frontend address (step 3 gives it, by default
   `https://bospell-web.onrender.com`):

   | Auth0 setting | Value |
   |---|---|
   | Allowed Callback URLs | `https://bospell-web.onrender.com/callback` |
   | Allowed Logout URLs | `https://bospell-web.onrender.com` |
   | Allowed Web Origins | `https://bospell-web.onrender.com` |

## 3. Render

1. In Render, choose **New → Blueprint** and pick this repo, branch `main`.
2. Render reads `render.yaml` and shows the database and the two services.
3. It asks for the values below. Everything else is set by `render.yaml`
   (the database address, `SESSION_SECRET`, the model version, BoOrtho on).

   | Setting | Value |
   |---|---|
   | `TISPELL_ADMIN_EMAILS` | admin emails, comma-separated |
   | `AUTH0_DOMAIN` | from step 2 |
   | `AUTH0_CLIENT_ID` | from step 2 |
   | `AUTH0_CLIENT_SECRET` | from step 2 |
   | `AUTH0_CALLBACK_URL` | `https://bospell-web.onrender.com/callback` |
   | `AUTH0_LOGOUT_RETURN_URL` | `https://bospell-web.onrender.com` |
   | `TISPELL_MODAL_URL` | from step 1 |
   | `TISPELL_MODAL_TOKEN` | from step 1 |

4. Click **Apply**. The first build takes a few minutes.

### If Render gives different addresses

The names `bospell-api` and `bospell-web` may already be taken on Render, and
then the addresses get a suffix (like `bospell-api-x1y2.onrender.com`).

- **Backend address different:** in `render.yaml`, replace
  `bospell-api.onrender.com` everywhere it appears (the frontend's `routes`) with the new
  address, then push to `main`.
- **Frontend address different:** use it everywhere `bospell-web.onrender.com`
  appears above: the three Auth0 settings, `AUTH0_CALLBACK_URL` and
  `AUTH0_LOGOUT_RETURN_URL`.

## 4. Check it

1. Open `https://bospell-web.onrender.com/health`. It should show
   `"status": "ok"`, `"database": true` and BoOrtho `"status": "ready"`.
2. Open `https://bospell-web.onrender.com`, log in, paste a few lines of
   Tibetan, and check that suggestions appear.
3. Log in with an email from `TISPELL_ADMIN_EMAILS` and check that the admin
   pages show.

## 5. Good to know

- **Plans:** `render.yaml` uses the free plans. Free services go to sleep when
  idle (the first visit then takes about a minute), the backend gets only
  512 MB of memory, and free databases are time-limited. For real use, choose
  paid plans for `bospell-api` and `bospell-db` in Render.
- **Updates:** both services redeploy by themselves on every push to `main`.
- **Data:** a new deployment starts with an empty database. To bring over
  existing documents and reviews, copy the old database with `pg_dump` and
  load it with `pg_restore` before people start using the new one.
- **Secrets:** never put the Auth0 secret or the Modal key in the repo. They
  only go in Render's settings.
