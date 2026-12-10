# frontend-spa — WappFlow TypeScript SPA

The new front-end for the WappFlow video server, built in phases. Phases
(b)–(d) are done: the shell, API client, auth (API key row) and EN/AR i18n
(b), the upload page at `/app/upload` (c), and the dashboard at
`/app/dashboard` with its six nested views — overview, videos, queue,
contacts, thumbnails, dispatcher (d). It is served as a preview at
**`/app`** while the legacy React app in `../frontend/` keeps working
untouched at `/dashboard`, `/upload`, and `/whatsapp`.

Phase (e) ports the WhatsApp connect page. Phase (f) renames
`frontend-spa/` → `frontend/`, the build output `app/web/dist-spa/` →
`app/web/dist/`, and the mount point `/app` → `/` once the legacy app is
deleted.

## Stack

- React 18.3.1 + react-router-dom 6 + TanStack Query 5
- TypeScript (strict) + Vite 5; Vitest + Testing Library for tests
- **Plain CSS files — no component library, no Tailwind.** The design is
  the user's own WappFlow system (frosted sidebar, 68px collapsed rail,
  instant mobile drawer, logical properties for Arabic RTL); a component
  library would fight those rules. CSS files also keep the server's strict
  CSP satisfiable (`script-src 'self'; style-src 'self'
  https://fonts.googleapis.com`): there are **zero inline `style` props**
  and zero inline scripts in this app, and fonts load via `<link>`.

## Develop

```sh
npm install
npm run dev        # http://localhost:5173/app/
```

Run the Python server separately on port 8000; Vite proxies `/api/v1` to
`http://localhost:8000`, so no CORS setup is needed. The router basename
and Vite `base` are both `/app`, matching the preview mount point.

## Build

```sh
npm run build      # tsc --noEmit (type errors fail the build) && vite build
```

Output goes to `../app/web/dist-spa/` (`index.html` + hashed `assets/*`,
not single-file). There is deliberately no `public/` directory: the server
only serves `index.html` and `assets/*`, so the favicon is an inline SVG
data URI and the brand mark is imported through CSS `url()` so Vite emits
it into `assets/`.

## Test

```sh
npm test           # vitest run (jsdom)
```

Covers the API client (base-path joining, key header, absolute server
paths, JSON/non-JSON/network errors, Arabic pass-through) and the shell
(nav render, connected pill, language switch to Arabic RTL).

## Conventions

- **API URLs are built only in `src/api/client.ts`** (`API_BASE`, typed
  `apiGet`/`apiPost`/`apiPatch`/`apiDelete`). Paths are relative to the
  base (`"whatsapp/status"`); a path starting with `/` is server-absolute
  and used as-is, so server-returned thumbnail/download paths are never
  double-prefixed. Network failure throws `ApiError(0, "")`; HTTP errors
  throw `ApiError(status, detail)`.
- **Storage keys match the legacy app**, so saved values carry over:
  `vu-key` (sessionStorage — memory + tab only, never in a URL, never
  logged), `vu-lang` (localStorage, `en`/`ar`), `vu-side` (localStorage,
  `"collapsed"` for the 68px rail).
- **i18n**: `src/i18n/strings.ts` — the EN table defines the keys, the AR
  table must satisfy `Record<StringKey, string>` so a missing Arabic
  string is a compile error. `t(key, vars)` interpolates `{var}` like the
  legacy app. The provider sets `<html lang>`/`<html dir>` and persists
  `vu-lang`.
- **CSS**: logical properties only (`margin-inline-start`,
  `inset-inline-start`, `padding-inline`, `text-align: start`) so RTL
  mirrors automatically; the mobile drawer transform is the one explicit
  `[dir="rtl"]` flip, as in the legacy Nav.
- Queries: health and WhatsApp status are shared cache entries
  (`["health"]`, `["whatsapp-status"]`, 5 s poll, retry off so a 401
  doesn't spam). Status polling waits until health is known and, when a
  key is required, until one is saved.
