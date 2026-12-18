// The app's left panel, shared by the home ("My docs") and the review editor —
// same layout Grammarly keeps on both screens. It owns the two primary actions:
//   * New document  → a blank compose page (/new)
//   * Upload        → OS file picker → straight into the editor with the file
// The user card and any extra footer (e.g. export buttons) are opt-in via props,
// so the review page can show a lighter panel with no profile section.
import { useCallback, useEffect, useRef, useState } from "react";
import { useNavigate, useSearchParams, useLocation } from "react-router-dom";
import { uploadDocument, getPool, deleteDocument } from "../api/client";
import { useSidebar, PanelToggle } from "../ui/sidebarState";

function displayName(email) {
  if (!email) return "there";
  const local = email.split("@")[0].replace(/[._-]+/g, " ").trim();
  if (!local) return "there";
  return local.replace(/\b\w/g, (c) => c.toUpperCase());
}

function initials(email) {
  const name = displayName(email);
  const parts = name.split(/\s+/).filter(Boolean);
  if (parts.length >= 2) return (parts[0][0] + parts[1][0]).toUpperCase();
  return (name.slice(0, 2) || "?").toUpperCase();
}

export default function Sidebar({ user = null, onLogout = null, footer = null }) {
  const navigate = useNavigate();
  const [params] = useSearchParams();
  const activeId = params.get("doc");
  const location = useLocation();
  const isAdminRoute = location.pathname === "/admin";
  const fileInputRef = useRef(null);
  const [uploading, setUploading] = useState(false);
  const [error, setError] = useState(null);
  const [docs, setDocs] = useState([]);
  const { collapsed } = useSidebar();

  // List every document in the panel (Grammarly-style), so you can switch
  // between them from anywhere. Re-fetched when the open document changes, so a
  // freshly created one shows up without a reload.
  const refreshDocs = useCallback(() => {
    return getPool().then((d) => setDocs(d || [])).catch(() => {});
  }, []);

  useEffect(() => {
    let alive = true;
    getPool().then((d) => alive && setDocs(d || [])).catch(() => {});
    return () => { alive = false; };
  }, [activeId]);

  const onDelete = useCallback(async (doc, event) => {
    event.stopPropagation();
    if (!window.confirm(`Delete "${doc.title}"? This can't be undone.`)) return;
    try {
      await deleteDocument(doc.id);
      await refreshDocs();
      // If we were viewing the one just deleted, go back to the list.
      if (String(doc.id) === String(activeId)) navigate("/");
    } catch (err) {
      setError(err.message || "Could not delete.");
    }
  }, [activeId, navigate, refreshDocs]);

  const onFileChosen = useCallback(
    async (e) => {
      const file = e.target.files?.[0];
      if (e.target) e.target.value = "";  // allow re-picking the same file
      if (!file) return;
      const lowerName = file.name.toLowerCase();
      if (!lowerName.endsWith(".txt") && !lowerName.endsWith(".docx")) {
        setError("Choose a .txt or .docx file.");
        return;
      }
      setUploading(true);
      setError(null);
      try {
        const created = await uploadDocument(file, file.name.replace(/\.[^.]+$/, ""));
        if (created?.id != null) navigate(`/review?doc=${created.id}`);
      } catch (err) {
        setError(err?.message || "Upload failed.");
      } finally {
        setUploading(false);
      }
    },
    [navigate]
  );

  // Collapsed = fully hidden. The re-open toggle lives in each screen's header
  // (see PanelToggle variant="header"), so nothing floats over the document.
  if (collapsed) return null;

  return (
    <aside className="sidebar">
      <input
        ref={fileInputRef}
        type="file"
        accept=".txt,.docx"
        hidden
        onChange={onFileChosen}
      />
      <div className="brand-row">
        <div
          className="brand"
          role="button"
          tabIndex={0}
          style={{ cursor: "pointer" }}
          onClick={() => navigate("/")}
          onKeyDown={(e) => { if (e.key === "Enter") navigate("/"); }}
        >
          <img className="brand-logo" src="/bdrc-logo.svg" alt="" />
          <span>BDRC BoSpell</span>
        </div>
        <PanelToggle />
      </div>

      <button className="btn primary side-action" onClick={() => navigate("/new")}>
        ＋ New document
      </button>
      <button
        className="btn side-action"
        onClick={() => fileInputRef.current && fileInputRef.current.click()}
        disabled={uploading}
      >
        {uploading ? "Uploading…" : "⤒ Upload"}
      </button>
      {error && <div className="side-error">{error}</div>}

      <nav className="side-nav" aria-label="navigation">
        <button className="side-link side-section-head" onClick={() => navigate("/")}>
          <span>My docs</span>
          <span className="side-count">{docs.length}</span>
        </button>
        <div className="side-doc-list">
          {docs.map((d) => (
            <div
              key={d.id}
              className={"side-doc-row" + (String(d.id) === String(activeId) ? " active" : "")}
            >
              <button
                className="side-link side-doc"
                onClick={() => navigate(`/review?doc=${d.id}`)}
                title={d.title}
              >
                <span className="side-doc-title">{d.title}</span>
              </button>
              <button
                className="side-doc-del"
                onClick={(e) => onDelete(d, e)}
                title={`Delete ${d.title}`}
                aria-label={`Delete ${d.title}`}
              >
                ✕
              </button>
            </div>
          ))}
        </div>
      </nav>

      <div className="side-spacer" />

      {footer}

      {user && (
        <div className="side-user">
          <div className="side-user-main">
            <span className="avatar">{initials(user.email)}</span>
            <span className="user-name" title={user.email}>{displayName(user.email)}</span>
            {/* Admins get a single entry point: the role badge IS the link to the
                admin page. Reviewers see a plain, non-clickable badge. */}
            {user.is_admin ? (
              <button
                className={"role-badge admin role-badge-link" + (isAdminRoute ? " active" : "")}
                onClick={() => navigate("/admin")}
                title="Open the admin page"
              >
                Admin
              </button>
            ) : (
              <span className="role-badge">Reviewer</span>
            )}
          </div>
          {onLogout && (
            <button className="btn ghost side-logout" onClick={onLogout}>Log out</button>
          )}
        </div>
      )}
    </aside>
  );
}
