import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// Vite config + Vitest config in one file.
// The dev server proxies /api and the auth routes to the FastAPI backend so the
// browser makes same-origin requests (cookies "just work", no CORS setup).
export default defineConfig({
  plugins: [react()],
  server: {
    port: 5173,
    proxy: {
      "/api": { target: process.env.VITE_BACKEND_ORIGIN || "http://localhost:8000", changeOrigin: true },
      "/login": { target: process.env.VITE_BACKEND_ORIGIN || "http://localhost:8000", changeOrigin: true },
      "/logout": { target: process.env.VITE_BACKEND_ORIGIN || "http://localhost:8000", changeOrigin: true },
      "/callback": { target: process.env.VITE_BACKEND_ORIGIN || "http://localhost:8000", changeOrigin: true },
      "/health": { target: process.env.VITE_BACKEND_ORIGIN || "http://localhost:8000", changeOrigin: true },
    },
  },
  test: {
    environment: "jsdom",
    globals: true,
    setupFiles: ["./src/setupTests.js"],
    css: false,
  },
});
