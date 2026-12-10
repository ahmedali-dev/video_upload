# frontend — WappFlow TypeScript SPA

The front-end for the WappFlow video server: a single-page app serving
`/dashboard` (overview, videos, queue, contacts, thumbnails,
dispatcher), `/upload` (chunked upload, download-from-a-link, TikTok
profile downloads) and `/whatsapp` (connect/QR/logout). It replaced
the legacy JSX app in the v40–v45 migration (API under `/api/v1` in
v40, this SPA previewed at `/app` in v41–v44 while the pages were
ported, cut over to the real paths in v45 — `/app/*` bookmarks now
308-redirect here, and legacy `dashboard#videos` hash bookmarks land
on the matching route).

## Stack

- React 18.3.1 + react-router-dom 6 + TanStack Query 5
- TypeScript (strict) + Vite 5; Vitest + Testing Library for tests
- **Plain CSS files — no component library, no Tailwind.** The design is
  the user's own WappFlow system (frosted sidebar, 68px collapsed rail,
  instant mobile drawer, logical properties for Arabic RTL); a component
  library would fight those rules. CSS files also keep the server's strict
  CSP satisfiable (`script-src 'self' 'wasm-unsafe-eval'; style-src 'self'
  https://fonts.googleapis.com`): there are **zero inline `style` props**
  and zero inline scripts in this app, and fonts load via `<link>`.
  Dynamic widths go through CSS variables set via CSSOM, never inline
  style attributes.

## Develop

```sh
npm install
npm run dev        # http://localhost:5173/dashboard
```

Run the Python server separately on port 8000; Vite proxies `/api/v1` to
`http://localhost:8000`, so no CORS setup is needed. Vite `base` is `/`,
matching the server mount.

## Build

```sh
npm run build      # tsc --noEmit (type errors fail the build) && vite build
```

Output goes to `../app/web/dist/` (`index.html` + hashed `assets/*`,
not single-file). The server needs no Node — it serves only the built
files, which ship in the release zip. There is deliberately no
`public/` directory: the server only serves `index.html` and
`assets/*`, so the favicon is an inline SVG data URI and the brand mark
is imported through CSS `url()` so Vite emits it into `assets/`.

## Test

```sh
npm test           # vitest run (jsdom)
```

Covers the API client (base-path joining, key header, absolute server
paths, JSON/non-JSON/network errors, Arabic pass-through), the shell
(nav render, connected pill, language switch to Arabic RTL), the
confirm dialog (v39 regression: a no-input confirm must submit), the
unified dropdown, caption templating, the queue timeline, the WhatsApp
page states, naming-template preview and the legacy-hash redirect.

## Conventions

- **API URLs are built only in `src/api/client.ts`** (`API_BASE`, typed
  `apiGet`/`apiPost`/`apiPatch`/`apiDelete` plus the upload/QR/SSE
  helpers). Paths are relative to the base (`"whatsapp/status"`); a path
  starting with `/` is server-absolute and used as-is, so
  server-returned thumbnail/download paths are never double-prefixed.
  Network failure throws `ApiError(0, "")`; HTTP errors throw
  `ApiError(status, detail)`. The API key is sent as `X-API-Key` —
  never in a URL (the queue SSE stream and the QR image authenticate
  with the header via fetch, not EventSource/`<img>`), never logged.
- **Storage keys match the old app**, so saved values carry over:
  `vu-key` (sessionStorage — memory + tab only), `vu-lang`
  (localStorage, `en`/`ar`), `vu-side` (localStorage, `"collapsed"` for
  the 68px rail), `vu-par` (upload parallelism).
- **i18n**: `src/i18n/strings.ts` — the EN table defines the keys, the AR
  table must satisfy `Record<StringKey, string>` so a missing Arabic
  string is a compile error. `t(key, vars)` interpolates `{var}`. The
  provider sets `<html lang>`/`<html dir>` and persists `vu-lang`.
- **CSS**: logical properties only (`margin-inline-start`,
  `inset-inline-start`, `padding-inline`, `text-align: start`) so RTL
  mirrors automatically; the mobile drawer transform is the one explicit
  `[dir="rtl"]` flip.
- **One Dropdown** (`src/components/Dropdown.tsx`) for dashboard and
  upload; with `id` it renders a hidden native `<select>` state holder
  so a `<label htmlFor>` keeps its association.
- Queries: health and WhatsApp status are shared cache entries
  (`["health"]`, `["whatsapp-status"]`, 5 s poll — 2 s on the connect
  page — retry off so a 401 doesn't spam). Status polling waits until
  health is known and, when a key is required, until one is saved.
