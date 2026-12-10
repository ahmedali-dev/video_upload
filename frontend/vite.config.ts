/// <reference types="vitest" />
import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// The WappFlow SPA: served by the Python server at /dashboard, /upload
// and /whatsapp (index.html + assets/* only, no public/ dir), so the base
// is / and the build output is app/web/dist with hashed assets. The
// strict CSP the server serves
// (script-src 'self'; style-src 'self' https://fonts.googleapis.com) means
// zero inline styles and zero inline scripts anywhere in this app.
export default defineConfig({
  base: "/",
  plugins: [react()],
  build: {
    outDir: "../app/web/dist",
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
