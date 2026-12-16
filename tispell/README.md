# TiSpell v2 backend — walking skeleton (TICKET 01)

A multi-annotator review platform ("Grammarly for Tibetan"): annotators review
a weak spell-correction model's output segment by segment and record the
correct answer, which becomes reusable labeled data.

This is the bootable foundation only. It contains:

- the **empty v2 schema** (`tispell/db/models.py`): `users`, `documents`,
  `segments`, `reviews` (append-only, many per segment), `claims`;
- the **current-user seam** (`tispell/app.py:get_current_user`): Auth0 when
  configured, else a dev-login fallback, with admin-ness from an allow-list;
- the **corrector seam** (`tispell/corrector.py`): `correct(text) ->
  {corrected_text, confidence}` with a deterministic `FakeCorrector`;
- a FastAPI app exposing `GET /health` and `GET /api/me`.

Upload/segmentation, model pre-compute, pool/claim, segment review, export,
Swagger docs, the React frontend and deploy are **later tickets** — not here.

## Install

```bash
pip install -r requirements-webapp.txt
```

## Run

```bash
export DATABASE_URL=postgresql://tispell:tispell@127.0.0.1:5433/tispell
uvicorn tispell.app:app --reload
```

The app imports and boots without `DATABASE_URL` (so `GET /health` reports
`database: false` and tests run on SQLite), but the API needs a reachable
Postgres to serve `GET /api/me`. See `.env.example` for all configuration.

Create the schema (the stand-in for migrations) once the DB is reachable:

```bash
python3 -c "from tispell.db.engine import create_all; create_all()"
```

### Local dev Postgres

```bash
docker run -d --name tispell-pg \
  -e POSTGRES_USER=tispell -e POSTGRES_PASSWORD=tispell -e POSTGRES_DB=tispell \
  -p 5433:5432 postgres:16
```

## Endpoints

| Method | Path       | Auth | Returns                                              |
|--------|------------|------|------------------------------------------------------|
| GET    | `/health`  | none | `{status, database}` — liveness + DB round-trip      |
| GET    | `/api/me`  | seam | `{id, email, role, is_admin, reliability_score, auth0_enabled}` |
| POST   | `/api/documents` | admin | upload a `.txt`/`.json` file (`file` + `title` multipart); segments it → `{id, title, status, segment_count}` |
| GET    | `/api/documents/{id}/segments` | user | the document's segments in `index` order |

### Upload & segmentation (ticket 02)

`.txt` is ingested verbatim; `.json` accepts an array of strings or of objects
with a `text` field (joined by newlines). The canonical text is split into
sentence segments on the Tibetan shad `།`; a segment longer than
`TISPELL_MAX_SEGMENT_CHARS` (default **300**) falls back to splitting on line
breaks, then on the tsheg `་`, then a hard character split — so no segment is
unmanageable. Segmentation is an **exact partition**: concatenating every
segment's `original_text` in order reproduces the input, and each segment stores
its `char_start` offset, so a document recombines exactly.

**Auth modes.** Auth0 is active only when `AUTH0_DOMAIN`, `AUTH0_CLIENT_ID` and
`AUTH0_CLIENT_SECRET` are all set; otherwise the dev-login fallback is used. In
dev-login mode the current user's email comes from the `X-Dev-User-Email`
header, then `TISPELL_DEV_USER_EMAIL`, then `dev@local`. A user's role is
re-derived from `TISPELL_ADMIN_EMAILS` on every request. (The Auth0 OAuth login
routes that populate the signed session are a later ticket; the seam already
branches on configuration.)

## Tests

A disposable in-memory SQLite database per test, the fake corrector injected,
and the HTTP API driven through `TestClient`:

```bash
python3 -m pytest tests/ -v
```

No DB, GPU or network is required — the suite is self-contained.

## Review pipeline (normalise → byT5 → archaic → particles)

Each segment is run through `tispell/pipeline.py`:

| # | step | where it runs | status |
|---|------|---------------|--------|
| 1 | `abbreviation` | normalisation package (Render, in-process) | placeholder (passthrough) |
| 2 | `alt_spell` | normalisation package | placeholder (passthrough) |
| 3 | `byt5` | Modal (or local) via the `Corrector` seam | real |
| 4 | `archaic` | normalisation package | placeholder (passthrough) |
| 5 | `particles` | `tibetan-particles`, always last | real |

* The review screen still diffs **raw upload → final pipeline output**.
* Every step's output is stored in `segments.stage_outputs`
  (`{"byt5_input": ..., "stages": [{"step", "output", "changed"}]}`).
* Step order is config: `TISPELL_PIPELINE_STEPS` (see `.env.example`);
  `TISPELL_PIPELINE=0` bypasses it.
* **Plugging in the real normalisation package:** install it (see the
  commented line in `requirements-webapp.txt`); it must expose
  `normalize(text, steps=None) -> str`. Set `TISPELL_NORMALIZER_MODULE` if its
  import name isn't `tibetan_normalizer`. No other code changes.
* Exports: `/api/admin/export.jsonl` rows now carry `byt5_input` (train byT5 on
  `byt5_input → final_text`); `/api/admin/step-feedback.jsonl` lists what each
  step changed and whether reviewers kept it (heuristic, syllable level).
* Existing databases get the new column automatically via `create_all()`.
  Segments scored before this change have no audit trail; their `byt5_input`
  falls back to the raw text.
