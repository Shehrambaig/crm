import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";
import tailwindcss from "@tailwindcss/vite";

// Dev proxy: the CRM API runs on :8099. Proxy /api, /podio and /health so the
// SPA can call them same-origin (no CORS) during development.
export default defineConfig({
  plugins: [react(), tailwindcss()],
  server: {
    proxy: {
      // ws:true so the live-coach WebSocket (/api/coach/ws) is proxied too (SSE is plain HTTP, unaffected).
      "/api": { target: "http://localhost:8099", ws: true },
      "/podio": "http://localhost:8099",
      "/auth": "http://localhost:8099",
      "/health": "http://localhost:8099",
    },
  },
  preview: {
    proxy: {
      "/api": { target: "http://localhost:8099", ws: true },
      "/podio": "http://localhost:8099",
      "/auth": "http://localhost:8099",
      "/health": "http://localhost:8099",
    },
  },
});
