/// <reference types="vitest" />
import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// Phase (b) preview SPA: served by the Python server at /app (index.html +
// assets/* only, no public/ dir), so the base is /app/ and the build output
// is app/web/dist-spa with hashed assets — deliberately NOT single-file,
// unlike the legacy frontend/ build. The strict CSP the parent serves
// (script-src 'self'; style-src 'self' https://fonts.googleapis.com) means
// zero inline styles and zero inline scripts anywhere in this app.
export default defineConfig({
  base: "/app/",
  plugins: [react()],
  build: {
    outDir: "../app/web/dist-spa",
    emptyOutDir: true,
  },
  server: {
    // `npm run dev` talks to the Python server on :8000 with no CORS setup.
    proxy: { "/api/v1": "http://localhost:8000" },
  },
  test: {
    environment: "jsdom",
    globals: true,
  },
});
