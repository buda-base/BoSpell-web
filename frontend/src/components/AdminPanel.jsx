// AdminPanel — admins only (routing gates it; see App.jsx). Shows corpus-wide
// counts and lets an admin download the full byT5 training data (every
// annotator's reviews across every document) as one JSONL file. Common users
// never reach this page; they download only their own corrected documents from
// the review screen.
import { useEffect, useState } from "react";
import { useAuth } from "../auth/AuthContext";
import { getAdminStats, downloadAuthedFile } from "../api/client";
import Sidebar from "./Sidebar";
import { useSidebar, PanelToggle } from "../ui/sidebarState";

const CORPUS_FILE = "tispell-training-corpus.jsonl";

export default function AdminPanel() {
  const { user, logout } = useAuth();
  const { collapsed } = useSidebar();
  const [stats, setStats] = useState(null);
  const [error, setError] = useState(null);
  const [downloading, setDownloading] = useState(false);

  useEffect(() => {
    let alive = true;
    getAdminStats()
      .then((s) => alive && setStats(s))
      .catch((e) => alive && setError(e.message || "Could not load stats."));
    return () => { alive = false; };
  }, []);

  const onDownload = async () => {
    setError(null);
    setDownloading(true);
    try {
      await downloadAuthedFile("/api/admin/export.jsonl", CORPUS_FILE);
    } catch (e) {
      setError(e.message || "Download failed.");
    } finally {
      setDownloading(false);
    }
  };

  const tiles = [
    { label: "Training rows", value: stats?.rows },
    { label: "Documents", value: stats?.documents },
    { label: "Annotators", value: stats?.reviewers },
    { label: "Human-edited", value: stats?.human_edited },
  ];

  return (
    <div className="shell">
      <Sidebar user={user} onLogout={logout} />

      <main className="workspace">
        <section className="section" aria-label="admin">
          <div className="section-head">
            {collapsed && <PanelToggle variant="header" />}
            <h2>Admin</h2>
          </div>

          {error && <div className="banner error" role="alert">{error}</div>}

          <p className="muted admin-lede">
            The full annotated corpus across every reviewer and document: the
            labelled pairs for training. Each line is one reviewed sentence
            (original → corrected), with the reviewer and action.
          </p>

          <div className="admin-stats">
            {tiles.map((t) => (
              <div className="admin-tile" key={t.label}>
                <span className="admin-tile-value">
                  {t.value == null ? "—" : t.value.toLocaleString()}
                </span>
                <span className="admin-tile-label">{t.label}</span>
              </div>
            ))}
          </div>

          <button
            className="btn primary"
            onClick={onDownload}
            disabled={downloading || !stats || stats.rows === 0}
            title="Download the full training corpus as JSONL"
          >
            {downloading ? "Preparing…" : "⤓ Download training data (.jsonl)"}
          </button>
          {stats && stats.rows === 0 && (
            <p className="muted admin-hint">No reviewed sentences yet, nothing to export.</p>
          )}

          {stats && stats.by_reviewer && stats.by_reviewer.length > 0 && (
            <div className="admin-reviewers">
              <h3>Annotators</h3>
              <table className="admin-table">
                <thead>
                  <tr>
                    <th>Annotator</th>
                    <th className="num">Rows</th>
                    <th className="num">Docs</th>
                    <th className="num">Edited</th>
                  </tr>
                </thead>
                <tbody>
                  {stats.by_reviewer.map((r) => (
                    <tr key={r.reviewer_id}>
                      <td>{r.reviewer_email || `user #${r.reviewer_id}`}</td>
                      <td className="num">{r.rows.toLocaleString()}</td>
                      <td className="num">{r.documents.toLocaleString()}</td>
                      <td className="num">{r.human_edited.toLocaleString()}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </section>
      </main>
    </div>
  );
}
