// Auth0 SPA configuration, read from Vite env at build time. When a domain and
// client id are present we run the @auth0/auth0-react flow (access tokens sent
// as Bearer); otherwise the app stays in dev-login mode and never loads the SDK.
// This mirrors the sibling buddhistAI-cataloger service's Auth0 setup.
export const auth0Domain = import.meta.env.VITE_AUTH0_DOMAIN || "";
export const auth0ClientId = import.meta.env.VITE_AUTH0_CLIENT_ID || "";
export const auth0Audience = import.meta.env.VITE_AUTH0_AUDIENCE || "";

export const auth0Configured = Boolean(auth0Domain && auth0ClientId);
