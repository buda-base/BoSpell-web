// Home: the reviewer's "My docs" screen. A clean document list plus the shared
// left panel (New document / Upload). All data comes from the real backend via
// src/api/client.js: GET /api/pool, POST /api/documents/{id}/claim, etc.
import { useCallback, useEffect, useMemo, useState } from "react";
import { useNavigate } from "react-router-dom";
import { useAuth } from "../auth/AuthContext";
import {
  getPool, claimDocument, releaseDocument, deleteDocument, resetDocument,
} from "../api/client";
import Sidebar from "./Sidebar";
import { useSidebar, PanelToggle } from "../ui/sidebarState";

// Review progress for a document, derived from reviewed/total segments.
function progressOf(doc) {
  const total = doc.total_segments || 0;
  const reviewed = doc.reviewed_segments || 0;
  const pct = total > 0 ? Math.round((reviewed / total) * 100) : 0;
  const complete = total > 0 && reviewed >= total;
  const started = reviewed > 0;
  return { total, reviewed, pct, complete, started };
}

// Whether the model has finished preparing the document for review.
function isReviewable(doc) {
  return doc.status === "ready" || doc.status === "in_progress" || doc.status === "done";
}

function ProgressBar({ doc }) {
  const { total, reviewed, pct, complete } = progressOf(doc);
  return (
    <div className="progress-row">
      <div className="progress-track">
        <div
          className={"progress-fill" + (complete ? " done" : "")}
          style={{ width: `${pct}%` }}
        />
      </div>
      <span className="progress-label">
        {total > 0 ? `${reviewed} / ${total} segments reviewed` : "No segments yet"}
      </span>
    </div>
  );
}

function WorkStatusPill({ doc }) {
  const { complete, started } = progressOf(doc);
  if (complete) return <span className="pill done">Done</span>;
  if (started) return <span className="pill progress">In progress</span>;
  if (doc.status === "failed") return <span className="pill pending">Failed</span>;
  if (!isReviewable(doc)) return <span className="pill pending">Checking</span>;
  return <span className="pill ready">Not started</span>;
}

// --- cards ------------------------------------------------------------------

function MyWorkCard({ doc, busy, onOpen, onRelease, onReset, onDelete }) {
  return (
    <div className="card doc-card">
      <div className="doc-head">
        <span className="doc-title">{doc.title}</span>
        <WorkStatusPill doc={doc} />
      </div>
      <ProgressBar doc={doc} />
      <div className="card-actions">
        <button
          className="btn primary sm"
          onClick={() => onOpen(doc)}
          disabled={!isReviewable(doc)}
          title={isReviewable(doc) ? "Open to review" : "Still checking spelling"}
        >
          {progressOf(doc).started ? "Continue" : "Start reviewing"}
        </button>
        {progressOf(doc).started && (
          <button className="btn ghost sm" onClick={() => onReset(doc)} disabled={busy}
            title="Erase every change and start this document from fresh">
            Start over
          </button>
        )}
        <button className="btn danger sm" onClick={() => onDelete(doc)} disabled={busy}>
          Delete
        </button>
      </div>
    </div>
  );
}

function PoolCard({ doc, busy, onClaim, onDelete }) {
  const heldByOther = doc.claimed && !doc.claimed_by_me;
  return (
    <div className="card doc-card">
      <div className="doc-head">
        <span className="doc-title">{doc.title}</span>
        {heldByOther ? (
          <span className="pill held">In use</span>
        ) : doc.status === "failed" ? (
          <span className="pill pending">Failed</span>
        ) : isReviewable(doc) ? (
          <span className="pill ready">Ready</span>
        ) : (
          <span className="pill pending">Checking</span>
        )}
      </div>
      <div className="doc-meta">
        {doc.total_segments || 0} segment{doc.total_segments === 1 ? "" : "s"}
        {heldByOther && doc.claimed_by ? ` · held by ${doc.claimed_by}` : ""}
      </div>
      <div className="card-actions">
        <button
          className="btn primary sm"
          onClick={() => onClaim(doc)}
          disabled={busy || heldByOther || !isReviewable(doc)}
          title={isReviewable(doc) ? "Start reviewing this document" : "Still checking spelling"}
        >
          {busy ? "Starting…" : doc.status === "failed" ? "Failed" : isReviewable(doc) ? "Start reviewing" : "Checking…"}
        </button>
        <button className="btn danger sm" onClick={() => onDelete(doc)} disabled={busy || heldByOther}>
          Delete
        </button>
      </div>
    </div>
  );
}

// --- screen -----------------------------------------------------------------

export default function Home() {
  const { user, logout } = useAuth();
  const { collapsed } = useSidebar();
  const navigate = useNavigate();

  const [documents, setDocuments] = useState(null); // null = not loaded yet
  const [error, setError] = useState(null);
  const [busyId, setBusyId] = useState(null);

  const load = useCallback(async () => {
    try {
      const docs = await getPool();
      setDocuments(docs);
      setError(null);
    } catch (e) {
      setError(e?.message || "Could not load the document pool.");
    }
  }, []);

  useEffect(() => {
    load();
  }, [load]);

  // Preparing is a background job. Ask again until it finishes, so the button
  // does not stay on "Preparing" after the suggestions are ready.
  useEffect(() => {
    const waiting = (documents || []).some(
      (d) => d.status === "new" || d.status === "processing"
    );
    if (!waiting) return undefined;
    const timer = setInterval(load, 4000);
    return () => clearInterval(timer);
  }, [documents, load]);

  const openReview = useCallback(
    (doc) => navigate(`/review?doc=${doc.id}`),
    [navigate]
  );

  const onClaim = useCallback(
    async (doc) => {
      setBusyId(doc.id);
      setError(null);
      try {
        await claimDocument(doc.id);
        // Open the document straight away rather than bouncing back to the list.
        navigate(`/review?doc=${doc.id}`);
        return;
      } catch (e) {
        if (e?.status === 409) {
          setError(`"${doc.title}" was just claimed by someone else.`);
          await load();
        } else {
          setError(e?.message || "Could not claim the document.");
        }
      } finally {
        setBusyId(null);
      }
    },
    [load, navigate]
  );

  const onRelease = useCallback(
    async (doc) => {
      setBusyId(doc.id);
      setError(null);
      try {
        await releaseDocument(doc.id);
        await load();
      } catch (e) {
        setError(e?.message || "Could not release the document.");
        await load();
      } finally {
        setBusyId(null);
      }
    },
    [load]
  );

  const onReset = useCallback(
    async (doc) => {
      if (!window.confirm(`Erase every change in "${doc.title}" and start from fresh?`)) return;
      setBusyId(doc.id);
      setError(null);
      try {
        await resetDocument(doc.id);
      } catch (e) {
        setError(e?.message || "Could not start the document over.");
      } finally {
        setBusyId(null);
        await load();
      }
    },
    [load]
  );

  const onDelete = useCallback(
    async (doc) => {
      if (!window.confirm(`Delete "${doc.title}" and everything reviewed in it? This cannot be undone.`)) {
        return;
      }
      setBusyId(doc.id);
      setError(null);
      try {
        await deleteDocument(doc.id);
      } catch (e) {
        setError(e?.message || "Could not delete the document.");
      } finally {
        setBusyId(null);
        await load();
      }
    },
    [load]
  );

  const loading = documents === null && !error;
  // One flat list of the reviewer's own documents (Grammarly-style), newest
  // first. Each card decides its own buttons from the document's progress.
  const allDocs = useMemo(() => {
    const docs = [...(documents || [])];
    docs.sort((a, b) => (b.id || 0) - (a.id || 0));
    return docs;
  }, [documents]);

  return (
    <div className="shell">
      <Sidebar user={user} onLogout={logout} />

      <main className="workspace">
        {error && <div className="banner error" role="alert">{error}</div>}

        {loading ? (
          <div className="grid">
            <div className="skeleton" />
            <div className="skeleton" />
            <div className="skeleton" />
          </div>
        ) : (
          <section className="section" aria-label="my-documents">
            <div className="section-head">
              {collapsed && <PanelToggle variant="header" />}
              <h2>My docs</h2>
              <span className="count">{allDocs.length} total</span>
            </div>
            {allDocs.length === 0 ? (
              <div className="empty">
                <span className="emoji">📄</span>
                No documents yet. Start with <strong>New document</strong> or <strong>Upload</strong>.
              </div>
            ) : (
              <div className="grid">
                {allDocs.map((doc) => (
                  (doc.claimed_by_me || (doc.reviewed_segments || 0) > 0) ? (
                    <MyWorkCard
                      key={doc.id}
                      doc={doc}
                      busy={busyId === doc.id}
                      onOpen={openReview}
                      onRelease={onRelease}
                      onReset={onReset}
                      onDelete={onDelete}
                    />
                  ) : (
                    <PoolCard
                      key={doc.id}
                      doc={doc}
                      busy={busyId === doc.id}
                      onClaim={onClaim}
                      onDelete={onDelete}
                    />
                  )
                ))}
              </div>
            )}
          </section>
        )}
      </main>
    </div>
  );
}
