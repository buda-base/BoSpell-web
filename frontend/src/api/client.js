// Shared API client. Every component talks to the backend through this module
// so the fetch details (base URL, credentials, dev-identity header) live in one
// place. TICKET 08 only exercises getMe(); the rest are the seams later tickets
// fill in.
//
// Requests are same-origin by default: the Vite dev server (see vite.config.js)
// proxies /api, /login, /logout and /callback to the FastAPI backend, so the
// browser never makes a cross-origin request and the Auth0 session cookie is
// sent automatically. Set VITE_API_BASE to point at a backend on another origin
// (CORS + cookie config then become your responsibility).

const API_BASE = import.meta.env.VITE_API_BASE || "";

// Dev-login fallback: when Auth0 is NOT configured, the backend reads identity
// from the X-Dev-User-Email header (tispell.auth.DEV_USER_HEADER). We persist
// the chosen email so a reload keeps you "logged in" as that identity.
const DEV_EMAIL_KEY = "tispell_dev_email";
const DEV_USER_HEADER = "X-Dev-User-Email";

export function getDevEmail() {
  try {
    return localStorage.getItem(DEV_EMAIL_KEY) || null;
  } catch {
    return null;
  }
}

export function setDevEmail(email) {
  try {
    if (email) localStorage.setItem(DEV_EMAIL_KEY, email);
    else localStorage.removeItem(DEV_EMAIL_KEY);
  } catch {
    /* storage unavailable (private mode) — identity just won't persist */
  }
}

function devHeaders() {
  const email = getDevEmail();
  return email ? { [DEV_USER_HEADER]: email } : {};
}

// Auth0 SPA mode: the AuthProvider registers a getter that returns a fresh
// access token (the SDK refreshes it under the hood). When one is registered we
// send `Authorization: Bearer <token>` instead of the dev-identity header, so
// the backend's JWKS seam verifies the request. No getter → dev-login headers.
let _accessTokenGetter = null;
export function setAccessTokenGetter(fn) {
  _accessTokenGetter = fn || null;
}

async function authHeaders() {
  if (_accessTokenGetter) {
    try {
      const token = await _accessTokenGetter();
      if (token) return { Authorization: `Bearer ${token}` };
    } catch {
      /* token refresh failed — fall through to an unauthenticated request */
    }
    return {};
  }
  return devHeaders();
}

/**
 * GET /api/me — the current user and role.
 * Resolves to { ok: true, user } on 200, { ok: false, status } otherwise
 * (401 = anonymous in Auth0 mode). Never throws on an auth failure; only a
 * network/transport error rejects.
 */
export async function getMe() {
  const res = await fetch(`${API_BASE}/api/me`, {
    method: "GET",
    credentials: "include",
    headers: { Accept: "application/json", ...(await authHeaders()) },
  });
  if (!res.ok) return { ok: false, status: res.status };
  return { ok: true, user: await res.json() };
}

async function requestJson(path, { method = "GET" } = {}) {
  const res = await fetch(`${API_BASE}${path}`, {
    method,
    credentials: "include",
    headers: { Accept: "application/json", ...(await authHeaders()) },
  });
  let body = null;
  try {
    body = await res.json();
  } catch {
    /* some responses (or errors) have no JSON body */
  }
  if (!res.ok) {
    const detail = body && body.detail ? body.detail : `Request failed (${res.status})`;
    const err = new Error(detail);
    err.status = res.status;
    throw err;
  }
  return body;
}

/**
 * GET /api/pool — the self-serve pool.
 * Resolves to an array of document rows:
 *   { id, title, status, total_segments, reviewed_segments,
 *     available, claimed, claimed_by_me, claimed_by, claimed_at }
 * Stale claims are swept server-side on every read.
 */
export async function getPool() {
  const body = await requestJson("/api/pool");
  return body.documents || [];
}

/**
 * POST /api/documents — upload one of your own .txt/.docx documents.
 * Any signed-in user may upload; the document is private to them. Resolves to
 * { id, title, status, segment_count }. Sends multipart/form-data; the browser
 * sets the Content-Type boundary, so we don't set it ourselves.
 */
export async function uploadDocument(file, title) {
  const form = new FormData();
  form.append("file", file);
  form.append("title", title);
  const res = await fetch(`${API_BASE}/api/documents`, {
    method: "POST",
    credentials: "include",
    headers: { Accept: "application/json", ...(await authHeaders()) },
    body: form,
  });
  let body = null;
  try {
    body = await res.json();
  } catch {
    /* no JSON body */
  }
  if (!res.ok) {
    const detail = body && body.detail ? body.detail : `Upload failed (${res.status})`;
    const err = new Error(detail);
    err.status = res.status;
    throw err;
  }
  return body;
}

/** POST /api/documents/{id}/claim — claim a document for the current reviewer.
 *  Throws with err.status === 409 if another reviewer already holds it. */
export async function claimDocument(documentId) {
  return requestJson(`/api/documents/${documentId}/claim`, { method: "POST" });
}

/** POST /api/documents/{id}/reset — erase every review and start from fresh. */
export async function resetDocument(documentId) {
  return requestJson(`/api/documents/${documentId}/reset`, { method: "POST" });
}

/** DELETE /api/segments/{id}/review — forget your reviews of one sentence (Undo). */
export async function clearReview(segmentId) {
  return requestJson(`/api/segments/${segmentId}/review`, { method: "DELETE" });
}

/** DELETE /api/documents/{id} — remove one of your documents for good. */
export async function deleteDocument(documentId) {
  return requestJson(`/api/documents/${documentId}`, { method: "DELETE" });
}

/** POST /api/documents/{id}/release — return a held document to the pool. */
export async function releaseDocument(documentId) {
  return requestJson(`/api/documents/${documentId}/release`, { method: "POST" });
}

/**
 * GET /api/documents/{id}/segments — a document and its segments, in order.
 * Each segment carries the model's suggestion plus `my_review` (the caller's
 * latest review of that segment, or null). Owner-only: 404 for others.
 */
export async function getDocumentSegments(documentId, scoredAfter) {
  // With `scoredAfter` (the `cursor` of an earlier answer) only the sentences
  // checked since then come back, so watching a book being checked never
  // re-downloads the whole book.
  const q = scoredAfter ? `?scored_after=${encodeURIComponent(scoredAfter)}` : "";
  return requestJson(`/api/documents/${documentId}/segments${q}`);
}

/** Tell the checker which sentence the reader is at, so it checks there next. */
export async function setReadingFocus(documentId, index) {
  try {
    await fetch(`${API_BASE}/api/documents/${documentId}/focus`, {
      method: "POST",
      credentials: "include",
      headers: { "Content-Type": "application/json", Accept: "application/json",
        ...(await authHeaders()) },
      body: JSON.stringify({ index }),
    });
  } catch {
    /* only a hint: checking carries on in order without it */
  }
}

/**
 * POST /api/segments/{id}/review — record one review action (append-only).
 * `payload` is { action: "accept"|"edit"|"keep"|"flag", final_text?, flag_reason? }.
 * Resolves to the created review row.
 */
export async function submitReview(segmentId, payload) {
  const res = await fetch(`${API_BASE}/api/segments/${segmentId}/review`, {
    method: "POST",
    credentials: "include",
    headers: {
      "Content-Type": "application/json",
      Accept: "application/json",
      ...(await authHeaders()),
    },
    body: JSON.stringify(payload),
  });
  let body = null;
  try {
    body = await res.json();
  } catch {
    /* no JSON body */
  }
  if (!res.ok) {
    const detail = body && body.detail ? body.detail : `Review failed (${res.status})`;
    const err = new Error(detail);
    err.status = res.status;
    throw err;
  }
  return body;
}

/** GET /api/documents/{id}/recombined — the document rebuilt from golden text. */
export async function getRecombined(documentId) {
  return requestJson(`/api/documents/${documentId}/recombined`);
}

/**
 * POST /api/rules/check — the free, public, rule-based normalizer (no login).
 * Resolves to { original, normalized, changed }.
 */
export async function checkRules(text) {
  const res = await fetch(`${API_BASE}/api/rules/check`, {
    method: "POST",
    headers: { "Content-Type": "application/json", Accept: "application/json" },
    body: JSON.stringify({ text }),
  });
  if (!res.ok) {
    const err = new Error(`Check failed (${res.status})`);
    err.status = res.status;
    throw err;
  }
  return res.json();
}

/** GET /api/admin/stats — headline counts for the admin dashboard (admin-only). */
export async function getAdminStats() {
  return requestJson("/api/admin/stats");
}

/**
 * Download a server file that needs auth, as `filename`. Fetches with the
 * session cookie and dev-identity header (a plain <a download> can send
 * neither), then saves the body. Used for the admin training-corpus export.
 */
export async function downloadAuthedFile(path, filename) {
  const res = await fetch(`${API_BASE}${path}`, {
    method: "GET",
    credentials: "include",
    headers: { ...(await authHeaders()) },
  });
  if (!res.ok) {
    const err = new Error(`Download failed (${res.status})`);
    err.status = res.status;
    throw err;
  }
  const text = await res.text();
  downloadText(filename, text, "application/x-ndjson;charset=utf-8");
  return text;
}

/** Trigger a browser download of `text` as `filename`. No-op without a DOM. */
export function downloadText(filename, text, type = "text/plain;charset=utf-8") {
  if (typeof document === "undefined" || typeof URL.createObjectURL !== "function") return;
  const blob = new Blob([text], { type });
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  a.remove();
  URL.revokeObjectURL(url);
}

// Server-side auth entry points. In Auth0 mode these are the backend's own
// routes (a later ticket wires /login and /callback); we just hand the browser
// over so the whole OAuth dance stays server-side — no SPA Auth0 SDK.
export function loginUrl() {
  return `${API_BASE}/login`;
}
/** Same entry point, but asks Auth0 to open its sign-up tab (open registration). */
export function signupUrl() {
  return `${API_BASE}/login?signup=1`;
}
export function logoutUrl() {
  return `${API_BASE}/logout`;
}
