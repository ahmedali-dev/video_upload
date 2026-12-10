# Video Upload API: Architecture, Routes and Integration Guide

A resumable upload service for large video files, designed to sit behind your own application server.

- **Upload server:** this project (FastAPI). It stores the videos.
- **Main server:** your application backend (Laravel, Node, Python, ...). It decides *who* may upload and keeps the records.
- **Client:** the app or web page your users use.

---

## 1. Architecture

```
 ┌────────┐ 1. "I want to upload movie.mp4"  ┌─────────────┐ 2. create upload      ┌───────────────┐
 │ Client │ ───────────────────────────────► │ Main server │ ────────────────────► │ Upload server │
 │        │ ◄─────────────────────────────── │ (your app)  │ ◄──────────────────── │               │
 └────────┘ 4. upload_id + upload_token + url └─────────────┘ 3. upload_id + token  └───────────────┘
      │                                              ▲  master key (X-API-Key)             ▲
      │ 5. send the video bytes (chunks), using only the upload_token                      │
      └────────────────────────────────────────────────────────────────────────────────────┘
      │ 6. POST …/complete  (upload server verifies size, hash, format)
      │ 7. "I'm done" ──► Main server ── GET /api/v1/uploads/{id} (master key) ──► confirms it is really complete
```

**Why this shape**

- The video bytes (many GB) go straight from the client to the upload server. The main server never carries them.
- The **master key** lives only on the main server. The client receives a **per-upload token** that works for that one upload and nothing else, so a leaked token cannot list videos, start other uploads, or touch someone else's upload.
- The main server stays in control: it authenticates the user, applies quotas and rules, and verifies completion itself instead of trusting the client.

### Two credentials

| Credential | Header | Held by | Can do |
|---|---|---|---|
| Master key | `X-API-Key` | Main server only | Everything: create uploads, list videos, and use any upload |
| Read-only key | `X-API-Key` | A dashboard or monitor | GET routes only: lists, thumbnails, downloads (never upload, delete, rename or send) |
| Upload token | `X-Upload-Token` | The end-user client | Status, send bytes, complete and abort for **its own upload only** |

The token is returned once, when the upload is created. The server stores only its hash. If `VIDEO_UPLOAD_API_KEY` is not set on the upload server, authentication is disabled entirely (testing only). A key set through the environment must be at least 32 characters, and the server refuses to start without one on a non-loopback address (see `VIDEO_UPLOAD_HOST` / `VIDEO_UPLOAD_ALLOW_NO_AUTH` in `README.md`). Download links are signed with `VIDEO_UPLOAD_LINK_SECRET` when it is set, falling back to the master key.

---

## 2. Upload server routes

Base URL: `http://<upload-server-ip>:8000` · API prefix: `/api/v1` (since v40) · Interactive docs: `/api/v1/docs` (off by default; set `VIDEO_UPLOAD_DISABLE_DOCS=0`)

The pre-v40 root paths (`/uploads`, `/videos`, `/whatsapp/send`, …) and the old `/v1/front-end/*` pages answer a `308` redirect to the paths below while `VIDEO_UPLOAD_LEGACY_REDIRECTS` is on (the default), so existing clients and signed links keep working; new clients should call `/api/v1` directly. The redirects are removed one release after the 41 Real Estate app moves to `/api/v1`.

| Method | Path | Credential | Purpose |
|---|---|---|---|
| `GET` | `/health` and `/api/v1/health` | none (minimal body) | Liveness; the full body (free space, `auth_required`, ffmpeg, catalogue, WhatsApp) needs a valid master or read-only key |
| `POST` | `/api/v1/uploads` | **master key** | Start an upload, returns `upload_id` and `upload_token` |
| `GET` | `/api/v1/uploads/{id}` | master or token | Progress (how many bytes the server has) |
| `PATCH` | `/api/v1/uploads/{id}` | master or token | Send bytes (a chunk or the whole file) |
| `POST` | `/api/v1/uploads/{id}/complete` | master or token | Verify and finalize |
| `DELETE` | `/api/v1/uploads/{id}` | master or token | Abort and delete the partial file |
| `GET` | `/api/v1/videos` | master or **read-only key** | List finished files |
| `GET` | `/api/v1/videos/{id}` | master or **read-only key** | Metadata of one finished video (size, type, name) |
| `POST` | `/api/v1/videos/from-link` | **master key** | Download a video from a TikTok/YouTube/Instagram link (`{"url"}`) → `202` with the job; one at a time, poll the job |
| `GET` | `/api/v1/videos/from-link` | master or **read-only key** | Recent link downloads (newest first, 20) + `ytdlp_available` |
| `GET` | `/api/v1/videos/from-link/{id}` | master or **read-only key** | One link download: `status` (`queued`/`downloading`/`ready`/`failed`), `title`, `site`, `duration_seconds`, `size_bytes`, `downloaded_bytes`, `total_bytes`, `percent`, `error`, `upload_id` |
| `GET` / `HEAD` | `/api/v1/videos/{id}/download` | master, read-only, or a signed link | Stream a finished video (server to server); with `VIDEO_UPLOAD_ACCEL_REDIRECT_PREFIX` set, an empty 200 with `X-Accel-Redirect` instead |
| `GET` | `/api/v1/uploads` | master or **read-only key** | List every upload (any status) from MongoDB: filter, search, sort, page |
| `POST` | `/api/v1/videos/{id}/link` | **master key** | Signed 5-minute download/play link for one video |
| `GET` / `POST` | `/api/v1/videos/{id}/thumbnail` | `GET`: master or read-only · `POST`: **master key** | Fetch the JPEG thumbnail / cut it again (`?at=seconds`) |
| `PATCH` | `/api/v1/videos/{id}` | **master key** | Rename the display title |
| `DELETE` | `/api/v1/videos/{id}` | **master key** | Delete a finished video and its thumbnail |
| `POST` | `/api/v1/videos/{id}/whatsapp` | **master key** | Send a finished video to a WhatsApp number `{"to", "caption"?, "as_document"?}` |
| `GET` | `/api/v1/whatsapp/status` | master or **read-only key** | `{enabled, state, connected, account}` of the WhatsApp link |
| `GET` | `/upload` | none (page only) | Browser upload page; asks for the API key |
| `GET` | `/dashboard` | none (page only) | Management dashboard; asks for the API key |

After 10 failed authentications from one IP in 5 minutes (bad API key, bad upload token or bad signed link), the server answers `429` with a `Retry-After` for 5 minutes, even for a valid key while the block lasts.

### Catalogue, thumbnails and dashboard (MongoDB + ffmpeg)

Set `VIDEO_UPLOAD_MONGO_URI` (for example `mongodb://127.0.0.1:27017`) and every upload gets one document in the `video_upload.videos` collection (`VIDEO_UPLOAD_MONGO_DB`, `VIDEO_UPLOAD_MONGO_COLLECTION`). The disk stays the source of truth for uploading and downloading; MongoDB is a queryable copy, and **a MongoDB outage never fails or slows an upload**: writes pause for 30 s and a background sync repairs the catalogue when it answers again. Without a URI, `GET /api/v1/uploads` and `PATCH /api/v1/videos/{id}` answer `503 MongoDB is not configured`; everything else works.

Document fields: `upload_id` (also `_id`), `filename`, `title` (editable), `size`, `status`, `created_at`, `updated_at`, `completed_at`, `stored_as`, `sha256`, `content_type`, `duration_seconds`, `width`, `height`, `video_codec`, `bit_rate`, `thumbnail_status`, `error`, `deleted_at`.

`status` is `uploading`, `complete`, `aborted` (client deleted it), `expired` (the stale-upload cleanup removed it), `rejected` (hash or format check failed, `error` says why) or `deleted` (removed from the dashboard; the record is kept as history). `thumbnail_status` is `pending`, `ready`, `failed` (ffmpeg could not read the file) or `unavailable` (ffmpeg is not installed).

On start-up the server compares the disk with MongoDB: videos uploaded before MongoDB was added are imported (and get thumbnails), and uploads that disappeared are marked `expired`. Your edited titles are never overwritten.

**`GET /api/v1/uploads`** (master key). Query: `status`, `q` (case-insensitive text in name/title; regex characters are literal), `sort` (`created_at` default, `updated_at`, `completed_at`, `size`, `filename`, `duration_seconds`), `order` (`desc` default / `asc`), `limit` (1–200, default 50), `skip`, `include_deleted`. Deleted videos are hidden unless `status=deleted` or `include_deleted=true`.

```json
{
  "items": [{
    "upload_id": "7c8b99fe08d949ebb575335d75884414", "filename": "villa.mp4", "title": "Villa tour",
    "size": 314572824, "status": "complete", "duration_seconds": 93.4, "width": 1920, "height": 1080,
    "video_codec": "h264", "thumbnail_status": "ready", "created_at": "2026-11-21T12:46:32+00:00",
    "download_url": "/videos/7c8b…/download", "thumbnail_url": "/videos/7c8b…/thumbnail"
  }, {
    "upload_id": "…", "filename": "tour2.mp4", "status": "uploading", "size": 900000000,
    "offset": 450000000, "progress": 0.5
  }],
  "total": 27, "limit": 50, "skip": 0,
  "summary": {"counts": {"uploading": 1, "complete": 26, "aborted": 0, "expired": 0, "rejected": 0, "deleted": 0}, "stored_bytes": 123456789}
}
```
`offset` and `progress` of an in-progress upload are read live from the disk, so they are never stale.

**Thumbnails.** After an upload completes the server runs `ffprobe` (duration, size, codec) and `ffmpeg` (one JPEG, 480 px wide by default, taken 10% into the video, at most 10 s in) in the background, a couple at a time. Files are stored in `data/thumbnails/<upload_id>.jpg`. `GET /api/v1/videos/{id}/thumbnail` returns it (`404` if none). `POST /api/v1/videos/{id}/thumbnail?at=12.5` cuts it again from another moment (a time past the end falls back to the first frame). Install ffmpeg (`apt install ffmpeg`, `brew install ffmpeg`) or point `VIDEO_UPLOAD_FFMPEG` / `VIDEO_UPLOAD_FFPROBE` at the programs; `VIDEO_UPLOAD_THUMBNAIL_WIDTH` sets the width.

**Signed links.** A browser cannot put the master key in a `<video>` or download link without exposing it. `POST /api/v1/videos/{id}/link` returns `{"url": "/videos/{id}/download?exp=…&sig=…", "expires_in": 300}`: valid for that one video, for five minutes, on the download route only (add `&disposition=inline` to play it). The dashboard uses this for **Play** and **Download**; Range requests work, so seeking works.

**`PATCH /api/v1/videos/{id}`** `{"title": "..."}` renames the display title only. **`DELETE /api/v1/videos/{id}`** removes the file, its registry entry and its thumbnail (`204`, `404` if unknown); only a plain file name inside `videos/` is ever deleted.

### Download from a link (TikTok / YouTube / Instagram)

`POST /api/v1/videos/from-link` (master key), body `{"url": "https://www.tiktok.com/@.../video/..."}`. The server validates the URL (must be public http(s); localhost and private addresses are refused), then downloads it in the background with the `yt-dlp` program and registers it exactly like a finished upload — thumbnail, catalogue entry, WhatsApp pre-warm — so it can be sent from the Dispatcher like any other video. It takes the best version up to 1080p as MP4; videos over `VIDEO_UPLOAD_WHATSAPP_MAX_MB` (default 2000) are refused, and so are playlists/channels (one video per link). Returns `202` at once: `{"id", "url", "status": "queued", ...}`. Poll `GET /api/v1/videos/from-link/{id}` (master or read-only key) for `status` (`queued`/`downloading`/`ready`/`failed`), live `downloaded_bytes`/`total_bytes`/`percent`, and `upload_id` when it is ready; `error` explains a failure. `GET /api/v1/videos/from-link` lists the 20 newest jobs and `ytdlp_available`. Downloads run one at a time; a second link waits in `queued`. Jobs are in memory only — a restart abandons a download in progress. `422` for a bad link, `503` when yt-dlp is not installed (`brew install yt-dlp`, or `pip install yt-dlp`; `VIDEO_UPLOAD_YTDLP` points at the program when it is not on PATH). Only download videos you have the right to use.

**Dashboard: `/dashboard`.** Open it from any device on the network and enter the API key (the master key: use it for yourself or trusted staff). It shows total stored size and counts, a card per upload with thumbnail, duration, resolution, size and status, a live progress bar for uploads in progress (auto-refresh every 2.5 s while anything is uploading), search, status filter, sorting, paging, and per video: Play, Download, Rename, new Thumbnail from a chosen second, and Delete (with confirmation). Buttons are icons (v27) — hover any button to see its label; counts that used to sit in a label ("Retry failed (3)") are badges on the icon. English and Arabic (right-to-left).

### WhatsApp sending (WAHA or Neonize)

Setup, login in the terminal and limits are in `README.md` ("Sending videos on WhatsApp"). Enable with `VIDEO_UPLOAD_WHATSAPP=1` and `VIDEO_UPLOAD_WAHA_URL=http://localhost:3000` (+ `VIDEO_UPLOAD_WAHA_API_KEY`) to send through a WAHA Docker container, or without `WAHA_URL` to use Neonize. The QR code is shown on the setup page `/whatsapp` (new in v27): scan it there, press the link button to start a login, or disconnect a linked phone. The page re-fetches the code every 5 s (a WhatsApp QR lives ~20 s), and the server draws the freshest code the login watcher saw, so it appears within a second of pressing Connect. The server also watches the WAHA session in the background (v27.3): a scan done any other way, or a session that appears after a WAHA restart, is noticed within seconds and the page flips to Connected by itself. The server log no longer prints the code (v27.1); `python -m app.whatsapp login` still shows it in the terminal. `GET /api/v1/whatsapp/status` includes `"backend"`.

`GET /api/v1/whatsapp/qr` (master key) returns the current login QR as a PNG (`Cache-Control: no-store`): `404` when no code is waiting, `409` when already connected, `503` when WhatsApp is disabled. With WAHA the PNG comes from WAHA's `/api/{session}/auth/qr`; with Neonize it is drawn (with `segno`) from the pairing string the backend reports. `POST /api/v1/whatsapp/connect` (master key) starts a login in the background and returns `202` (`{"status": "connecting"}` if one is already running, `409` when already connected). `POST /api/v1/whatsapp/logout` (master key) unlinks the phone and returns the new state.

`POST /api/v1/videos/{id}/whatsapp` (master key), body `{"to": "+966501234567", "caption": "optional, up to 1024 characters", "as_document": null}`. `as_document` forces a document (`true`) or a playable video (`false`); left out, videos over the video cap are resized to fit instead of being sent as documents (a forced document is never resized). The WhatsApp-ready copy is built in the background as soon as the upload completes (`VIDEO_UPLOAD_WHATSAPP_PREWARM=1`, the default), so a send starts with the conversion already done; the link WAHA gets for a video is valid for 10 minutes when that copy is ready, or long enough to cover the conversion when it is not. Success: `{"upload_id", "message_id", "to": "…4567", "sent_as": "video"|"document", "size"}`; the `last_whatsapp` field of the catalogue document records when and to which (masked) number.

#### Text messages and groups (new in v29)

`POST /api/v1/whatsapp/send-text` (master key) sends a plain text message **at once** — it is not queued. Body `{"to": "+966501234567", "text": "…"}`; `text` is at most 20000 characters (longer is a `422`). `to` accepts three forms:

| `to` | What it is | How it is sent |
|---|---|---|
| `+966501234567`, `0501234567`, `966501234567@c.us` | A phone number (optional `@c.us` suffix) | Normalized with `VIDEO_UPLOAD_WHATSAPP_COUNTRY_CODE`, exactly like `/api/v1/whatsapp/send`, then sent to `…@c.us`. The number is checked against WhatsApp first (`422` if it is not on WhatsApp) |
| `120363012345678@g.us` (dashed `120363…-123…@g.us` also allowed) | A group id | Passed through as the `chatId` unchanged |
| `123456789012345@lid` | A LID (how WAHA's NOWEB engine addresses DMs) | Passed through as the `chatId` unchanged; there is no LID-to-phone lookup |

Success: `{"message_id", "to"}` — the phone number is masked (`…4567`), a group id or LID is returned as-is. Errors: `400` bad number or empty text, `422` number not on WhatsApp, `502` the send failed (a 5xx from WAHA means the text may or may not have arrived: check WhatsApp, it is not retried automatically), `503` WhatsApp not connected. Both backends send text (WAHA via `POST /api/sendText`, Neonize via `send_message`).

`GET /api/v1/whatsapp/groups` (read-only key) lists the groups this account is in: `{"groups": [{"id": "120363…@g.us", "name": "…"}]}`. WAHA reads them from `GET /api/{session}/groups` (a bare array, or a `{"groups": [...]}` wrapper; the name comes from `name`, falling back to `subject`); Neonize lists its joined groups. `503` when WhatsApp is not connected.

| Status | Meaning |
|---|---|
| `400` | The number is not valid; write it with the country code |
| `404` | Unknown video |
| `413` | Larger than `VIDEO_UPLOAD_WHATSAPP_MAX_MB` (default 2000; videos over 180 MB go as a document); use `GET /api/v1/videos/{id}/download` instead |
| `422` | The number is not on WhatsApp; nothing was sent |
| `502` | Sending failed part-way. The video may or may not have arrived: check before sending again. It is **not** retried automatically. (Also returned, with "Nothing was sent", if the number lookup failed or WAHA refused the request) |
| `503` | WhatsApp is disabled, not logged in, or not connected |

`GET /health` and `GET /api/v1/uploads` include `"whatsapp"`: `disabled`, `connecting`, `waiting_for_scan`, `connected`, `disconnected`, `logged_out` or `error`.

#### Queue: many videos, many numbers, one request

`POST /api/v1/whatsapp/send` (master key) puts sends in a queue and returns `202` at once. Background workers send them in parallel — different numbers at once, one person's videos in order — with a pause between sends. Nothing is sent inside the request. `VIDEO_UPLOAD_WHATSAPP_WORKERS` (default 5 on WAHA, 1 on Neonize, max 10) sets how many run at once. `VIDEO_UPLOAD_WHATSAPP_PARALLEL_SAME_NUMBER=1` also sends several videos to the same number at once (they may arrive in any order). A finished job carries `timings` (seconds per stage: check / convert / send).

```json
{"to": ["+966501234567", "0551112222"], "video_ids": ["<id1>", "<id2>"], "caption": "Villas", "as_document": null}
```

`to` is one number or a list. Order is: all videos to the first number, then the second number. The request is all-or-nothing (`400` bad number or too many sends, `404` unknown video, `413` video over the server's WhatsApp limit, `503` WhatsApp not enabled). At most `VIDEO_UPLOAD_WHATSAPP_BATCH_MAX` (default 50) sends per request. Response: `{"batch_id", "queued", "duplicates", "whatsapp", "jobs": [...]}`. The same video for the same number is not queued twice while it is still waiting or sending (`duplicate: true`).

| Route | What it does |
|---|---|
| `GET /api/v1/whatsapp/queue?status=&batch_id=&limit=` | `{counts, paused, user_paused, workers, whatsapp, jobs}`, newest first; `position` on waiting jobs (1 = next) |
| `GET /api/v1/whatsapp/jobs/{id}` | One job |
| `POST /api/v1/whatsapp/jobs/{id}/cancel` | Cancel a *waiting* job (`409` if it is sending or finished) |
| `POST /api/v1/whatsapp/jobs/{id}/retry` | Queue a `failed`, `unconfirmed` or `cancelled` job again (`409` otherwise) |
| `POST /api/v1/whatsapp/queue/cancel` `{"batch_id": "..."}` | Cancel every waiting job (optionally one batch) |
| `POST /api/v1/whatsapp/queue/retry-failed` | Re-queue every `failed` job at once (`unconfirmed` is never included) |
| `POST /api/v1/whatsapp/queue/pause` `{"paused": true/false}` | Pause the queue (sends in progress finish) or resume it |

Job `status`: `queued`, `sending`, `sent`, `failed` (nothing was sent; `error` says why), `unconfirmed` (broke part-way or the server stopped: it **may** have arrived and is **never** retried automatically; check WhatsApp, then retry), `cancelled`. Numbers are masked in every response. While WhatsApp is disconnected, jobs wait and `paused` is `true`.

### Browser upload page: `/upload`

Open `http://<upload-server-ip>:8000/upload` in a browser. Enter the API key, choose or drag in one or more videos, press the play button to start uploading. Up to *Files at once* (default 3) upload in parallel; each file has its own progress row, and the strip shows overall progress, speed and time left. A failed file does not stop the others (the retry button). It resumes each file if you add it again after a drop or reload, and the trash button deletes the partial uploads. Buttons are icons (v27) — hover any button to see its label. The checksum is calculated in a background worker while uploading and sent to `/complete`, so uploads start immediately. English and Arabic (right-to-left) are built in.

The page is served without a key and contains no secrets, but the key you type is the **master key**, so use it yourself or for trusted staff. Your end users should go through the main server flow below, where they only ever receive a token for one upload. `GET /health` returns `auth_required` to a caller with a valid key; without one it answers only `{"status": "ok"}`, and the page then defaults to asking for a key.

### `POST /api/v1/uploads` (master key)

Body (JSON): `filename` (string), `size` (integer bytes), `sha256` (optional: hex SHA-256 of the whole file). You may declare the hash here or send it later in the body of `POST /api/v1/uploads/{id}/complete`; sending it late lets a client hash the file while uploading. Either way the server hashes the bytes as they arrive and returns its own `sha256` in the complete response.

Response `201`:
```json
{
  "upload_id": "7c8b99fe08d949ebb575335d75884414",
  "upload_token": "kQ3x…(43 characters)",
  "filename": "movie.mp4",
  "size": 314572824,
  "offset": 0,
  "status": "uploading",
  "chunk_size": 16777216
}
```
Errors: `401` bad master key, `413` file over the size limit, `415` extension not allowed, `422` invalid body, `507` not enough disk space.

### `GET /api/v1/uploads/{id}` (master or token)

```json
{ "upload_id": "7c8b…", "filename": "movie.mp4", "size": 314572824,
  "offset": 62914560, "status": "uploading", "busy": false }
```
- `offset`: bytes stored so far. Resume from here.
- `busy: true`: a write is still finishing (for example after a dropped connection). Wait a moment and ask again.
- When finished: `status` is `"complete"` and `stored_as` holds the final file name.

### `PATCH /api/v1/uploads/{id}` (master or token)

- Header `Upload-Offset: <n>` (required) must equal the server's current offset.
- Body: the raw bytes (not multipart, not JSON). Send the whole file or chunks of 4–16 MiB.

Response `200`: `{"upload_id": "...", "offset": 8388608, "size": 314572824, "complete": false}`.

| Status | Meaning | What to do |
|---|---|---|
| `409` + `detail.offset` | Wrong `Upload-Offset` | Continue from the returned offset |
| `409` (text detail) | Another request is writing, or the upload is already complete | Ask `GET /api/v1/uploads/{id}`, then continue or complete |
| `413` | Body larger than the remaining declared size | Fix the chunk length |
| `415` | Content is not a valid video for this extension. **Upload is deleted** | Start a new upload with a correct file |
| `401` | Missing or wrong credential | Check the token |

### `POST /api/v1/uploads/{id}/complete` (master or token)

Optional JSON body `{"sha256": "<hex>"}` (use it if you did not declare the hash at create). Verifies size, SHA-256 and the file's format, then moves the file into place. The server hashes while receiving, so this is normally near-instant; use a generous timeout anyway. Safe to call twice.

Response `200`: `{"upload_id": "...", "status": "complete", "stored_as": "movie-7c8b99fe.mp4", ...}`.
Errors: `409` not all bytes received; `422` hash mismatch or invalid video (**upload is deleted**, start over).

### `DELETE /api/v1/uploads/{id}` and `GET /api/v1/videos`

`DELETE` returns `204` and removes the partial file. `GET /api/v1/videos` (master key) returns `[{"name", "size", "modified"}]`.

### Download a finished video (server to server)

For your **main server** only. It needs the master key or the read-only key; an upload token is refused. Your main server decides who may see a video, then streams it on, so a browser never sees this server's address or key.

| Method | Path | Purpose |
|---|---|---|
| `GET` / `HEAD` | `/api/v1/videos/{upload_id}/download` | Stream the file, or just its headers |
| `GET` | `/api/v1/videos/{upload_id}` | JSON: `filename`, `size`, `content_type`, `sha256`, `completed_at`. Use it to check a size limit without streaming |

**The reference is the `upload_id`** returned when the upload was created and completed. Save it with your record. The server treats it only as a lookup key: it must be exactly 32 lowercase hex characters and have an entry in the registry (`registry/<id>.json`, written when an upload completes and never swept). The file name comes from that entry, never from the request, and is opened only if it is a plain file directly inside `videos/` (symlinks, directories and names containing a path separator are refused) whose size still equals the size verified at upload. A file that was copied into `videos/` by hand has no registry entry and cannot be downloaded.

Query parameter `disposition=attachment` (default) or `inline`.

Success: `200` (or `206` for a `Range` request) with `Content-Type` (`video/mp4`, `video/quicktime`, `video/webm`, ...), `Content-Length`, `Content-Disposition` (ASCII fallback plus an RFC 5987 UTF-8 name, control characters and quotes removed), `Accept-Ranges: bytes`, `ETag` (the file's SHA-256), `Cache-Control: private, no-store`, `X-Content-Type-Options: nosniff`. A single `Range` is honoured (resume and seeking), as is `If-Range` with the ETag. Several ranges or a malformed `Range` header get the whole file. The file is read in 1 MiB chunks, so memory stays flat. With `VIDEO_UPLOAD_ACCEL_REDIRECT_PREFIX` set, the response is instead an empty `200` with `X-Accel-Redirect` to the file's internal path, and the proxy serves the bytes (and the `Range` requests) — see `README.md` ("Secure setup").

| Status | Meaning |
|---|---|
| `401` | Missing or wrong master/read-only key (an upload token is not accepted here) |
| `404` | Invalid reference, unknown reference, an upload that never completed, or a registry entry that points somewhere unsafe |
| `410` | Registered, but the file is gone or its size no longer matches. Do not retry |
| `416` | Range starts past the end of the file (`Content-Range: bytes */size`) |
| `422` | Bad `disposition` value |

If the file fails while streaming, the connection is cut so the client sees a truncated download instead of a short file that looks complete. Check `Content-Length` against the bytes received.

**Calling it from your main server** (sketch for a Next.js route handler; not run here). Check the user's permission first, then stream:

```ts
const upstream = await fetch(`${process.env.VIDEO_SERVER_URL}/videos/${uploadId}/download`, {
  headers: { "X-API-Key": process.env.VIDEO_SERVER_KEY!, ...(range ? { Range: range } : {}) },
  cache: "no-store",
  signal: request.signal,            // stop pulling if the user disconnects
});
if (upstream.status === 404 || upstream.status === 410) return notFound();   // never forward upstream bodies
if (!upstream.ok) return new Response("Video unavailable", { status: 502 });
return new Response(upstream.body, {                       // body is a stream, not buffered
  status: upstream.status,
  headers: pick(upstream.headers, ["content-type", "content-length", "content-disposition", "content-range", "accept-ranges"]),
});
```

**Size limits.** Downloads have no size limit. `VIDEO_UPLOAD_MAX_UPLOAD_GB` limits uploads only. Any WhatsApp limit is applied by the main server; read the size with `GET /api/v1/videos/{id}` first.

**Deploying this version**
1. Deploy the new code and restart. Keep a single Uvicorn worker.
2. On first start the server creates `registry/` and registers uploads that completed under the previous version if their staging record still exists (staging records are removed 24 hours after completion). It logs a warning listing any file in `videos/` that is not registered; those cannot be downloaded.
3. Keep `registry/` on the same persistent volume as `videos/` and back them up together. Without its registry entry a video returns `404`.
4. Behind nginx or another proxy, for these routes set `proxy_buffering off;` and a long `proxy_read_timeout`, and do not cache. Keep the upload server reachable only from your main server and your upload clients.
5. Check: `curl -I -H "X-API-Key: $KEY" http://<server>:8000/api/v1/videos/<upload_id>/download` returns `200` with the right `Content-Length`.

New environment variables in this version: see the configuration table in `README.md` (`VIDEO_UPLOAD_HOST`, `VIDEO_UPLOAD_ALLOW_NO_AUTH`, `VIDEO_UPLOAD_LINK_SECRET`, `VIDEO_UPLOAD_READONLY_KEY`, `VIDEO_UPLOAD_DISABLE_DOCS`, `VIDEO_UPLOAD_WHATSAPP_PREWARM`, `VIDEO_UPLOAD_FFMPEG_ENCODER`, `VIDEO_UPLOAD_WHATSAPP_TARGET_HEIGHT`, `VIDEO_UPLOAD_WHATSAPP_CRF`, `VIDEO_UPLOAD_WHATSAPP_BATCH_MAX`, `VIDEO_UPLOAD_ACCEL_REDIRECT_PREFIX`, `VIDEO_UPLOAD_YTDLP`; `VIDEO_UPLOAD_VERIFY_FFPROBE` now defaults to `1`).

---

## 3. Main server: what you implement

Two endpoints on your own application. The paths are yours to choose; the project's `main_server_example.py` uses these.

| Your route | What it does |
|---|---|
| `POST /api/videos/uploads` | Authenticate the user and apply your rules. Call `POST /api/v1/uploads` on the upload server with the master key. Save `upload_id` with the user. Return `upload_id`, `upload_token`, `upload_url` (public address of the upload server plus `/api/v1/uploads/{id}`) and `chunk_size` to the client. |
| `POST /api/videos/uploads/{id}/confirm` | Check the upload belongs to this user. Call `GET /api/v1/uploads/{id}` with the master key and require `status == "complete"`. Save `stored_as` against your own record (property, listing, and so on). |

Pass the upload server's `413`, `415` and `507` errors on to the user. Treat an upload-server `401` as **your** misconfiguration (wrong master key) and return `502`, not `401`.

### Python (FastAPI)

The ready-made version is `main_server_example.py` in the project. Run it with:

```bash
export UPLOAD_SERVER_URL=http://127.0.0.1:8000             # how the main server reaches the upload server
export UPLOAD_SERVER_PUBLIC_URL=http://192.168.1.50:8000   # how CLIENTS reach it
export UPLOAD_SERVER_API_KEY=<same value as VIDEO_UPLOAD_API_KEY>
uvicorn main_server_example:app --port 9000
```
Replace its placeholder `current_user` with your real authentication, and its in-memory `uploads` dict with a database table.

### Laravel (not run here; adapt to your app)

```php
// config/services.php:  'upload' => ['url' => env('UPLOAD_URL'), 'public_url' => env('UPLOAD_PUBLIC_URL'), 'key' => env('UPLOAD_KEY')],

use Illuminate\Http\Request;
use Illuminate\Support\Facades\Http;

class VideoUploadController extends Controller
{
    private function upload()
    {
        return Http::withHeaders(['X-API-Key' => config('services.upload.key')])
            ->baseUrl(config('services.upload.url'))->timeout(30);
    }

    public function start(Request $request)
    {
        $data = $request->validate([
            'filename' => 'required|string|max:255',
            'size'     => 'required|integer|min:1',
            'sha256'   => ['nullable', 'regex:/^[0-9a-fA-F]{64}$/'],
        ]);

        $res = $this->upload()->post('/uploads', $data);
        if ($res->status() === 401) abort(502, 'Not authorised on the upload server');
        if ($res->failed()) return response()->json(['message' => $res->json('detail')], $res->status());

        $info = $res->json();
        // Save $info['upload_id'] with auth()->id() in your database here.

        return response()->json([
            'upload_id'    => $info['upload_id'],
            'upload_token' => $info['upload_token'],
            'upload_url'   => rtrim(config('services.upload.public_url'), '/') . '/uploads/' . $info['upload_id'],
            'chunk_size'   => $info['chunk_size'],
            'filename'     => $info['filename'],
            'size'         => $info['size'],
        ], 201);
    }

    public function confirm(Request $request, string $uploadId)
    {
        // Look up $uploadId in your database and abort(404) unless it belongs to auth()->user().
        $info = $this->upload()->get("/uploads/{$uploadId}")->throw()->json();
        abort_unless($info['status'] === 'complete', 409, 'Upload is not finished');
        // Save $info['stored_as'] on your record here.
        return ['upload_id' => $uploadId, 'status' => 'complete', 'stored_as' => $info['stored_as']];
    }
}
```

---

## 4. Client: what it does

### Rules every client should follow

1. **Hash first.** Compute the SHA-256 of the whole file (streaming, never loading it all into memory) and send it when asking the main server to start.
2. **Send bytes with the token only.** Use `X-Upload-Token` against the `upload_url`. Never put the master key in a client.
3. **Trust the server's offset.** On a `409` or any network error, ask `GET upload_url` and continue from `offset`. If `busy` is `true`, wait and ask again.
4. **Retry with backoff** (1s, 2s, 4s, up to about 30s) on network errors and `5xx`.
5. **Call `…/complete`** on the upload server, then tell the main server to `confirm`.
6. **Save the session** (`upload_id`, `upload_token`, `upload_url`) locally so a restarted app can resume. Unfinished uploads are deleted after 24 hours of inactivity by default.
7. **After `415` or `422`** the upload is gone. Fix the file and start a new upload.

### Python (included `client_example.py`)

```bash
python client_example.py http://main-server:9000 movie.mp4 --backend \
    --header "Authorization: Bearer <your login token>"
```
Re-run the same command after an interruption and it resumes.

Several files at once (hashing runs in the background while uploading):
```bash
python client_example.py http://main-server:9000 a.mp4 b.mp4 c.mp4 --backend \
    --header "Authorization: Bearer <token>" --parallel 4
```
The main server's start route can leave `sha256` out; the client sends it to `/complete`.

### Browser or Node 18+ (fetch)

```js
const MAIN = "https://app.example.com";       // your main server
const authHeaders = { Authorization: "Bearer " + userLoginToken };

// sha256OfFile: incremental hashing, e.g. with hash-wasm (crypto.subtle needs the whole file in memory)
async function uploadVideo(file, sha256Promise) {   // start hashing first, await it only at the end
  // 1. ask the main server to start
  const start = await fetch(`${MAIN}/api/videos/uploads`, {
    method: "POST",
    headers: { ...authHeaders, "Content-Type": "application/json" },
    body: JSON.stringify({ filename: file.name, size: file.size }),
  });
  if (!start.ok) throw new Error(`start failed: ${start.status}`);
  const { upload_id, upload_token, upload_url, chunk_size } = await start.json();
  const tok = { "X-Upload-Token": upload_token };

  // 2. send the bytes straight to the upload server
  let offset = 0, failures = 0;
  while (offset < file.size) {
    try {
      const r = await fetch(upload_url, {
        method: "PATCH",
        headers: { ...tok, "Upload-Offset": String(offset) },
        body: file.slice(offset, offset + chunk_size),
      });
      if (r.status === 409) {                       // trust the server's offset
        const s = await (await fetch(upload_url, { headers: tok })).json();
        if (s.status === "complete" || s.offset >= file.size) break;
        offset = s.offset; await new Promise((x) => setTimeout(x, 500)); continue;
      }
      if (!r.ok) throw new Error(`PATCH ${r.status}`);
      offset = (await r.json()).offset; failures = 0;
    } catch (err) {
      if (++failures > 8) throw err;
      await new Promise((x) => setTimeout(x, Math.min(2 ** failures, 30) * 1000));
      const s = await fetch(upload_url, { headers: tok });
      if (s.ok) offset = (await s.json()).offset;
    }
  }

  // 3. verify on the upload server, then 4. let the main server confirm
  const done = await fetch(`${upload_url}/complete`, {
    method: "POST",
    headers: { ...tok, "Content-Type": "application/json" },
    body: JSON.stringify({ sha256: await sha256Promise }),   // hashed in the background while uploading
  });
  if (!done.ok) throw new Error(`complete failed: ${done.status} ${await done.text()}`);
  const confirm = await fetch(`${MAIN}/api/videos/uploads/${upload_id}/confirm`, { method: "POST", headers: authHeaders });
  if (!confirm.ok) throw new Error(`confirm failed: ${confirm.status}`);
  return confirm.json();
}
```

**CORS:** a web page on a different origin than the upload server needs that origin allowed. Start the upload server with `VIDEO_UPLOAD_CORS_ORIGINS=https://app.example.com` (comma-separated for several). Native apps and server-side clients do not need it.

---

## 5. Status code cheat sheet

| Code | Where | Meaning |
|---|---|---|
| 200 / 201 / 204 | all | OK / created / aborted |
| 401 | upload server | Missing or wrong master key or upload token (also: token used on another upload, or token used on a master-only route) |
| 404 | `/api/v1/uploads/{id}` (master key) | Unknown or expired upload |
| 409 | `PATCH`, `/complete`, `DELETE` | Wrong offset, write in progress, incomplete, or already complete |
| 413 | `POST`, `PATCH` | Too large |
| 415 | `POST`, `PATCH` | Extension not allowed, or content is not a matching video |
| 422 | all | Invalid request, or hash or format check failed at `/complete` |
| 502 | main server | Main server cannot reach, or is not authorised on, the upload server |
| 507 | `POST /api/v1/uploads` | Not enough free disk space |

An unknown upload id used with a **token** returns `401`, not `404`, so a token holder cannot probe which ids exist.


### Progress of a send

While a job has `status: "sending"`, `GET /api/v1/whatsapp/queue` and `GET /api/v1/whatsapp/jobs/{id}` include `progress: {"stage": "uploading", "fraction": 0.42}`. Stages: `starting`, `checking`, `converting`, `uploading`, `fetching` (WAHA downloads the file itself), `sending`, `done`. `fraction` is `null` when a stage has no byte count. Videos over 180 MB (`VIDEO_UPLOAD_WHATSAPP_VIDEO_MAX_MB`) are sent as a document.
