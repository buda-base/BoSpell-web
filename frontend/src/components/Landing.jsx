// Public landing page (no login). Anyone can read it and try the FREE,
// rule-based cleaner: deterministic tsheg/shad/whitespace normalization plus
// particle correction (the tibetan_particles package), no model and no account.
// Signing in unlocks the full byT5 reviewer and private documents.
import { useState } from "react";
import { useNavigate } from "react-router-dom";
import { checkRules } from "../api/client";

const SAMPLE = "བཀྲ་ཤིས་  བདེ་ལེགས །  ཆོས་གི་དོན་ལ་འདིའི ལུང་་";

export default function Landing() {
  const navigate = useNavigate();
  // Always land on BoSpell's own branded sign-in card first (like the sibling
  // cataloger app's LoginPage); that card is what then hands off to Auth0. This
  // keeps BoSpell branding in front instead of dropping users straight onto
  // Auth0's generic hosted page.
  const signIn = () => navigate("/login");
  // New users get the same card, hinted to start on Auth0's sign-up screen.
  const getStarted = () => navigate("/login", { state: { signup: true } });
  const [text, setText] = useState("");
  const [result, setResult] = useState(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(null);

  const onCheck = async (value) => {
    const input = value != null ? value : text;
    if (!input.trim()) return;
    setBusy(true);
    setError(null);
    try {
      setResult(await checkRules(input));
    } catch (e) {
      setError(e.message || "Could not run the check.");
    } finally {
      setBusy(false);
    }
  };

  const onTrySample = () => {
    setText(SAMPLE);
    onCheck(SAMPLE);
  };

  const copy = () => {
    if (result?.normalized && navigator.clipboard) {
      navigator.clipboard.writeText(result.normalized).catch(() => {});
    }
  };

  return (
    <div className="landing">
      <header className="landing-nav">
        <div className="brand">
          <img className="brand-logo" src="/bdrc-logo.svg" alt="" />
          <span>BDRC BoSpell</span>
        </div>
        <button className="btn primary sm" onClick={signIn}>
          Sign in
        </button>
      </header>

      <main className="landing-main">
        <section className="landing-hero">
          <h1>Write <span className="hero-accent">clear</span>, correct Tibetan.</h1>
          <p className="landing-sub">
            A spelling and proofreading assistant built for བོད་ཡིག. Try the free
            cleaner below, no account needed, or sign in to proofread full
            documents.
          </p>
          <div className="landing-cta">
            <button className="btn primary" onClick={getStarted}>Create a free account</button>
          </div>
        </section>

        <section className="landing-try" aria-label="free-checker">
          <div className="try-head">
            <h2>Free instant cleaner</h2>
            <span className="try-badge">No sign-in · instant · free</span>
          </div>
          <textarea
            className="tib try-input"
            value={text}
            onChange={(e) => setText(e.target.value)}
            placeholder="Paste Tibetan text here…"
            rows={5}
          />
          <div className="try-actions">
            <button className="btn primary" onClick={() => onCheck()} disabled={busy || !text.trim()}>
              {busy ? "Checking…" : "Clean up"}
            </button>
            <button className="btn ghost sm" onClick={onTrySample} disabled={busy}>
              Try a sample
            </button>
          </div>

          {error && <div className="banner error" role="alert">{error}</div>}

          {result && (
            <div className="try-result">
              <div className="try-result-head">
                <span className={"try-tag" + (result.changed ? " changed" : " clean")}>
                  {result.changed ? "Cleaned up" : "Already clean"}
                </span>
                {result.changed && (
                  <button className="btn ghost sm" onClick={copy}>Copy result</button>
                )}
              </div>
              <p className="tib try-output">{result.normalized || ""}</p>
            </div>
          )}

          <p className="try-note muted">
            The free cleaner fixes spacing, tsheg (་) and shad (།) placement,
            Unicode form, and common particle errors (གི · གྱི · ཀྱི). For full
            spelling correction, <button className="linklike" onClick={signIn}>sign in</button>.
          </p>
        </section>
      </main>
    </div>
  );
}
