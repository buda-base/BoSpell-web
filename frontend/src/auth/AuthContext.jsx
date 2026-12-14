// Auth state for the whole app. Three modes, so both the new SPA flow and the
// existing server-side flow keep working:
//
//   1. Auth0 SPA mode — chosen at build time when VITE_AUTH0_* is configured.
//      The @auth0/auth0-react SDK runs login and holds an access token; API
//      calls carry `Authorization: Bearer`, the backend verifies it via JWKS,
//      and the user row is auto-created on the first `GET /api/me` (no separate
//      signup). Mirrors the sibling buddhistAI-cataloger service.
//   2. Server-Auth0 mode — VITE_AUTH0_* is NOT set, but the backend reports
//      `auth0_enabled` (it runs the Regular-Web-App OAuth dance). Login/logout
//      hand off to the backend's /login and /logout routes; identity rides a
//      session cookie. This is the flow that worked before the SPA migration.
//   3. Dev mode — no Auth0 anywhere: identity is the X-Dev-User-Email header,
//      and "logging in" means choosing an email.
//
// All three expose the SAME context shape, so consumers never branch on mode.
import { createContext, useCallback, useContext, useEffect, useState } from "react";
import { Auth0Provider, useAuth0 } from "@auth0/auth0-react";
import {
  getMe,
  getDevEmail,
  setDevEmail,
  setAccessTokenGetter,
  loginUrl,
  signupUrl,
  logoutUrl,
} from "../api/client";
import {
  auth0Configured,
  auth0Domain,
  auth0ClientId,
  auth0Audience,
} from "./auth0Config";

const AuthContext = createContext(null);

// --------------------------------------------------------------------------
// Backend-driven mode (modes 2 & 3): the backend tells us, via /api/me, whether
// it is in server-side Auth0 mode or dev mode, and we defer login/logout to it.
// --------------------------------------------------------------------------
function BackendAuthProvider({ children }) {
  const [user, setUser] = useState(null); // null = anonymous
  const [auth0Enabled, setAuth0Enabled] = useState(false);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState(null);

  const refresh = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const res = await getMe();
      if (res.ok) {
        setAuth0Enabled(!!res.user.auth0_enabled);
        if (res.user.auth0_enabled) {
          setUser(res.user); // signed in via the session cookie
        } else {
          setUser(getDevEmail() ? res.user : null); // dev: only once chosen
        }
      } else {
        if (res.status === 401) setAuth0Enabled(true); // 401 implies Auth0 mode
        setUser(null);
      }
    } catch (e) {
      setError(e?.message || "Could not reach the backend");
      setUser(null);
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    refresh();
  }, [refresh]);

  const loginDev = async (email) => {
    setDevEmail(email.trim());
    await refresh();
  };

  const loginAuth0 = () => {
    window.location.assign(loginUrl());
  };

  const signupAuth0 = () => {
    window.location.assign(signupUrl());
  };

  const logout = () => {
    if (auth0Enabled) {
      window.location.assign(logoutUrl());
      return;
    }
    setDevEmail(null);
    setUser(null);
  };

  const value = {
    user,
    auth0Enabled,
    loading,
    error,
    isAuthenticated: !!user,
    refresh,
    loginDev,
    loginAuth0,
    signupAuth0,
    logout,
  };
  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}

// --------------------------------------------------------------------------
// Auth0 SPA mode (mode 1): wire the SDK's access token into the API client, then
// resolve our own user/role from GET /api/me (which auto-provisions on first
// sight).
// --------------------------------------------------------------------------
function Auth0Bridge({ children }) {
  const {
    isAuthenticated,
    isLoading: sdkLoading,
    loginWithRedirect,
    logout: sdkLogout,
    getAccessTokenSilently,
  } = useAuth0();
  const [user, setUser] = useState(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState(null);

  // Give the API client a token getter as soon as we are authenticated; clear it
  // on sign-out so requests stop carrying a stale Bearer header.
  useEffect(() => {
    if (isAuthenticated) {
      setAccessTokenGetter(() => getAccessTokenSilently());
      return () => setAccessTokenGetter(null);
    }
    setAccessTokenGetter(null);
    return () => setAccessTokenGetter(null);
  }, [isAuthenticated, getAccessTokenSilently]);

  const refresh = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const res = await getMe(); // creates the user row on first authed call
      setUser(res.ok ? res.user : null);
    } catch (e) {
      setError(e?.message || "Could not reach the backend");
      setUser(null);
    } finally {
      setLoading(false);
    }
  }, []);

  // Once the SDK finishes and we are authenticated, provision + load identity.
  useEffect(() => {
    if (sdkLoading) return;
    if (isAuthenticated) refresh();
    else {
      setUser(null);
      setLoading(false);
    }
  }, [sdkLoading, isAuthenticated, refresh]);

  const loginAuth0 = () => loginWithRedirect();
  const signupAuth0 = () =>
    loginWithRedirect({ authorizationParams: { screen_hint: "signup" } });
  const logout = () =>
    sdkLogout({ logoutParams: { returnTo: window.location.origin } });

  const value = {
    user,
    auth0Enabled: true,
    loading: loading || sdkLoading,
    error,
    isAuthenticated: isAuthenticated && !!user,
    refresh,
    loginDev: async () => {},
    loginAuth0,
    signupAuth0,
    logout,
  };
  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}

export function AuthProvider({ children }) {
  if (!auth0Configured) return <BackendAuthProvider>{children}</BackendAuthProvider>;
  return (
    <Auth0Provider
      domain={auth0Domain}
      clientId={auth0ClientId}
      authorizationParams={{
        redirect_uri: window.location.origin,
        scope: "openid profile email",
        ...(auth0Audience ? { audience: auth0Audience } : {}),
      }}
      cacheLocation="localstorage"
      useRefreshTokens
      useRefreshTokensFallback
    >
      <Auth0Bridge>{children}</Auth0Bridge>
    </Auth0Provider>
  );
}

export function useAuth() {
  const ctx = useContext(AuthContext);
  if (!ctx) throw new Error("useAuth must be used within an AuthProvider");
  return ctx;
}
