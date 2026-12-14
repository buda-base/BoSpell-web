// A blank, clean compose page (Grammarly "New doc" style): type or paste
// Tibetan text and it reviews itself — no button. When you pause, the text is
// sent through the same upload path as a file and you drop into the review
// editor where the model's suggestions stream in. The shared left panel keeps
// New document / Upload / home within reach, same as every other screen.
import { useCallback, useEffect, useRef, useState } from "react";
import { useNavigate } from "react-router-dom";
import { uploadDocument } from "../api/client";
import Sidebar from "./Sidebar";

const IDLE_MS = 1400;  // auto-review once the reader stops typing/pasting

export default function NewDocument() {
  const navigate = useNavigate();
  const [text, setText] = useState("");
  const [preparing, setPreparing] = useState(false);
  const [error, setError] = useState(null);
  const timerRef = useRef(null);
  const startedRef = useRef(false);

  const startReview = useCallback(
    async (value) => {
      if (startedRef.current) return;
      const body = String(value || "").trim();
      if (!body) return;
      startedRef.current = true;
      clearTimeout(timerRef.current);
      const title = body.split("\n")[0].slice(0, 60) || "Untitled";
      const file = new File([value], `${title}.txt`, { type: "text/plain" });
      setPreparing(true);
      setError(null);
      try {
        const created = await uploadDocument(file, title);
        if (created?.id != null) {
          navigate(`/review?doc=${created.id}`);
          return;
        }
        navigate("/");
      } catch (e) {
        setError(e?.message || "Could not start the review.");
        setPreparing(false);
        startedRef.current = false;
      }
    },
    [navigate]
  );

  const onChange = useCallback(
    (e) => {
      const v = e.target.value;
      setText(v);
      clearTimeout(timerRef.current);
      if (v.trim() && !startedRef.current) {
        timerRef.current = setTimeout(() => startReview(v), IDLE_MS);
      }
    },
    [startReview]
  );

  useEffect(() => () => clearTimeout(timerRef.current), []);

  return (
    <div className="shell">
      <Sidebar />
      <main className="workspace compose-main">
        <header className="compose-top">
          <span className="compose-doc-title">New document</span>
          {preparing && (
            <span className="compose-status">
              <span className="prep-spinner small" aria-hidden="true" /> Checking…
            </span>
          )}
        </header>

        {error && <div className="banner error" role="alert">{error}</div>}

        <textarea
          className="tib compose-area"
          autoFocus
          placeholder="Start typing or paste your Tibetan text here. It checks itself when you pause."
          value={text}
          onChange={onChange}
          disabled={preparing}
        />
      </main>
    </div>
  );
}
