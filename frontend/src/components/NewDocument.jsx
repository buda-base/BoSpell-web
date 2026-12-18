// A blank, clean compose page: type or paste Tibetan text, then check it.
// Typing never starts a check by itself (a stray letter used to become a
// document): the reader clicks "Check spelling" or presses Cmd/Ctrl+Enter.
// Pasting a passage is the common case, so a paste that brings real Tibetan
// text starts the check straight away. Either way the text goes through the
// same upload path as a file and the reader lands in the review editor, where
// the suggestions stream in. The shared left panel keeps New document /
// Upload / home within reach, same as every other screen.
import { useCallback, useRef, useState } from "react";
import { useNavigate } from "react-router-dom";
import { uploadDocument } from "../api/client";
import Sidebar from "./Sidebar";

// Tibetan script block. A check only makes sense once there is some.
const TIBETAN = /[ༀ-࿿]/;
// A paste this long (in characters, Tibetan included) is a passage, not a
// stray word, so it is checked without waiting for the button.
export const PASTE_AUTO_MIN = 10;

export function hasTibetan(text) {
  return TIBETAN.test(String(text || ""));
}

// Should this paste start the check on its own?
export function pasteStartsCheck(pasted) {
  const s = String(pasted || "").trim();
  return s.length >= PASTE_AUTO_MIN && hasTibetan(s);
}

export default function NewDocument() {
  const navigate = useNavigate();
  const [text, setText] = useState("");
  const [preparing, setPreparing] = useState(false);
  const [error, setError] = useState(null);
  const startedRef = useRef(false);
  const autoRef = useRef(false);  // the next change is a paste that should check

  const startReview = useCallback(
    async (value) => {
      if (startedRef.current) return;
      const body = String(value || "").trim();
      if (!body || !hasTibetan(body)) return;
      startedRef.current = true;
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

  const onPaste = useCallback((e) => {
    autoRef.current = pasteStartsCheck(e.clipboardData?.getData("text"));
  }, []);

  const onChange = useCallback(
    (e) => {
      const v = e.target.value;
      setText(v);
      if (autoRef.current) {
        autoRef.current = false;
        startReview(v);
      }
    },
    [startReview]
  );

  const onKeyDown = useCallback(
    (e) => {
      if (e.key === "Enter" && (e.metaKey || e.ctrlKey)) {
        e.preventDefault();
        startReview(text);
      }
    },
    [startReview, text]
  );

  const ready = hasTibetan(text) && !preparing;

  return (
    <div className="shell">
      <Sidebar />
      <main className="workspace compose-main">
        <header className="compose-top">
          <span className="compose-doc-title">New document</span>
          {preparing ? (
            <span className="compose-status">
              <span className="prep-spinner small" aria-hidden="true" /> Checking…
            </span>
          ) : (
            <>
            {text.trim() && !hasTibetan(text) && (
              // Say why the button is off, so it never looks broken.
              <span className="compose-hint" role="status">
                BoSpell checks Tibetan text. Add some Tibetan to check spelling.
              </span>
            )}
            <button
              type="button"
              className="btn primary sm compose-check"
              disabled={!ready}
              title={ready ? "Check spelling (Cmd/Ctrl+Enter)" : "Type or paste some Tibetan text first"}
              onClick={() => startReview(text)}
            >
              Check spelling
            </button>
            </>
          )}
        </header>

        {error && <div className="banner error" role="alert">{error}</div>}

        <textarea
          className="tib compose-area"
          autoFocus
          placeholder="Paste your Tibetan text here and it is checked straight away. Or type it, then click Check spelling (Cmd/Ctrl+Enter)."
          value={text}
          onChange={onChange}
          onPaste={onPaste}
          onKeyDown={onKeyDown}
          disabled={preparing}
        />
      </main>
    </div>
  );
}
