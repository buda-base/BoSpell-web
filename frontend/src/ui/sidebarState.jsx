// Shared "is the left panel collapsed?" state, lifted out of Sidebar so the
// content screens can show their own re-open toggle in their header. That way a
// collapsed panel leaves NO floating icon and NO stub rail over the document —
// it just disappears, and a small toggle sits inline next to the page title
// (the pattern Notion / Linear use).
import { createContext, useCallback, useContext, useState } from "react";

const KEY = "tispell_sidebar_collapsed";
const SidebarCtx = createContext(null);

export function SidebarProvider({ children }) {
  const [collapsed, setCollapsed] = useState(() => {
    try { return localStorage.getItem(KEY) === "1"; } catch { return false; }
  });
  const toggle = useCallback(() => {
    setCollapsed((c) => {
      const next = !c;
      try { localStorage.setItem(KEY, next ? "1" : "0"); } catch { /* ignore */ }
      return next;
    });
  }, []);
  return (
    <SidebarCtx.Provider value={{ collapsed, toggle }}>{children}</SidebarCtx.Provider>
  );
}

export function useSidebar() {
  return useContext(SidebarCtx) || { collapsed: false, toggle: () => {} };
}

// Grammarly-style "toggle side panel" glyph: a framed rectangle with a rail.
export function PanelIcon({ size = 20 }) {
  return (
    <svg width={size} height={size} viewBox="0 0 24 24" fill="none"
      stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round"
      aria-hidden="true">
      <rect x="3" y="4.5" width="18" height="15" rx="2.5" />
      <line x1="9" y1="4.5" x2="9" y2="19.5" />
    </svg>
  );
}

// The button that hides / shows the panel. `variant="header"` is the one the
// content screens render (only while collapsed); the sidebar renders the plain
// one in its brand row.
export function PanelToggle({ variant = "sidebar" }) {
  const { collapsed, toggle } = useSidebar();
  const label = collapsed ? "Show panel" : "Hide panel";
  return (
    <button
      className={"panel-toggle" + (variant === "header" ? " panel-toggle-header" : "")}
      onClick={toggle}
      title={label}
      aria-label={label}
    >
      <PanelIcon />
    </button>
  );
}
