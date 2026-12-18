// Branded sign-in page. In Auth0 mode the landing's "Sign in" goes straight to
// Auth0, so this page is mainly reached by a deep link while logged out; it
// still offers a clean "Continue" button. In dev mode it hosts the identity
// form (sent as the X-Dev-User-Email header on every request).
import { useState } from "react";
import { useNavigate, useLocation } from "react-router-dom";
import { useAuth } from "../auth/AuthContext";

export default function Login() {
  const { auth0Enabled, loginDev, loginAuth0, signupAuth0, loading, error } = useAuth();
  const [email, setEmail] = useState("dev@local");
  const navigate = useNavigate();
  const location = useLocation();
  const from = location.state?.from?.pathname || "/";
  const wantsSignup = !!location.state?.signup;

  const onSubmit = async (e) => {
    e.preventDefault();
    if (!email.trim()) return;
    await loginDev(email);
    navigate(from, { replace: true });
  };

  return (
    <div className="auth-page">
      <div className="auth-card">
        <div className="brand auth-brand">
          <img className="brand-logo" src="/bdrc-logo.svg" alt="" />
          <span>BDRC BoSpell</span>
        </div>
        <h1 className="auth-title">{auth0Enabled && wantsSignup ? "Create your account" : "Sign in"}</h1>
        <p className="auth-sub">Review Tibetan documents and improve the spell checker.</p>

        {error && <div className="banner error" role="alert">Backend unreachable: {error}</div>}

        {auth0Enabled ? (
          <div className="auth-form">
            <button
              className="btn primary auth-btn"
              onClick={wantsSignup ? signupAuth0 : loginAuth0}
              disabled={loading}
            >
              {wantsSignup ? "Create a free account" : "Continue with Auth0"}
            </button>
            <button
              className="linklike auth-switch"
              onClick={wantsSignup ? loginAuth0 : signupAuth0}
              disabled={loading}
            >
              {wantsSignup
                ? "Already have an account? Sign in"
                : "New here? Create a free account"}
            </button>
          </div>
        ) : (
          <form onSubmit={onSubmit} className="auth-form">
            <label htmlFor="dev-email" className="auth-label">Developer sign-in as</label>
            <input
              id="dev-email"
              type="email"
              value={email}
              onChange={(e) => setEmail(e.target.value)}
              placeholder="you@example.com"
              className="auth-input"
            />
            <button type="submit" className="btn primary auth-btn" disabled={loading}>
              Continue
            </button>
            <p className="auth-hint">
              Auth0 isn’t configured, so the dev-login fallback is active. Emails
              in <code>TISPELL_ADMIN_EMAILS</code> get the admin role.
            </p>
          </form>
        )}

        <button className="linklike auth-back" onClick={() => navigate("/")}>
          ← Back to home
        </button>
      </div>
    </div>
  );
}
