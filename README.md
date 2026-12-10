# Local video upload API (FastAPI)

Resumable, streaming upload of large video files over a trusted local network.

- **Streams to disk**: memory stays flat (a few MB) regardless of file size.
- **Resumable**: a dropped Wi-Fi connection costs one chunk, not the whole file.
- **Verified**: SHA-256 of the whole file, magic-byte format check, optional `ffprobe`.
- **Atomic**: data lands in `staging/` and is renamed into `videos/` only after every check passes.
- **Self-cleaning**: abandoned partial uploads are deleted by a background sweep.

## Run it

Works on Python 3.9 and newer (tested on 3.9 and 3.13); ffmpeg is only needed for thumbnails.

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt

export VIDEO_UPLOAD_API_KEY="<at-least-32-random-characters>"
export VIDEO_UPLOAD_DATA_DIR=/path/with/lots/of/space   # default: ./data
export VIDEO_UPLOAD_HOST=0.0.0.0                         # the address uvicorn binds below

uvicorn app.main:app --host 0.0.0.0 --port 8000 --timeout-keep-alive 75
```

`--host 0.0.0.0` makes it reachable from other devices. Set `VIDEO_UPLOAD_HOST` to the
same host you pass to uvicorn: with no API key, the server refuses to start on
anything but a loopback address (unless `VIDEO_UPLOAD_ALLOW_NO_AUTH=1`). Then:

1. Find the machine's address (`ipconfig getifaddr en0` on macOS, `hostname -I` on Linux) and give it a **reserved IP in your router** so it does not change.
2. Allow inbound TCP on port 8000 from your local subnet in the OS firewall (macOS asks the first time).
3. Open `http://<ip>:8000/api/v1/docs` from any device — only if you enabled the API docs
   (`VIDEO_UPLOAD_DISABLE_DOCS=0`; they are off by default). Use **Authorize** to enter the API key, then try the endpoints.

Upload a file from the command line:

```bash
pip install httpx
python client_example.py http://<ip>:8000 /path/to/movie.mp4 --api-key "choose-a-long-random-string"
```

Re-running the same command after an interruption resumes where it stopped.

## Upload page (browser)

Open **`http://<server-ip>:8000/upload`** from any device on the network.

1. Enter the API key (the page asks only if the server has one set).
2. Choose or drag in **one or more** videos, set **Files at once** (default 3), then press **Start upload**.

### Download from a link (TikTok, YouTube, Instagram)

Paste a video link in the **Download from a link** box at the top of the upload page. The server downloads it in the background (one at a time) and saves it to your library like a normal upload — thumbnail and all — so you can send it on WhatsApp from the Dispatcher like any other video. It takes the best version up to 1080p as MP4, and refuses videos over the 2 GB WhatsApp cap (`VIDEO_UPLOAD_WHATSAPP_MAX_MB`). Only download videos you have the right to use.

This needs **yt-dlp** on the server, as a separate program (the server calls it; it is not a Python package in `requirements.txt`): on a Mac `brew install yt-dlp`, or `pip install yt-dlp` (on Python 3.9 that installs the last 3.9-compatible release, which still works — for the newest yt-dlp use Homebrew). If it is missing, the box tells you and the API answers `503`. Point `VIDEO_UPLOAD_YTDLP` at the program when it is not on PATH. Links that need a login, or are region/age restricted, fail with yt-dlp's message and nothing is saved.

Each file gets its own row with a progress bar and status; the strip shows overall progress, combined speed and time left. One failed file does not stop the others, and **Retry failed** re-queues them. You can add more files while an upload is running. If the connection drops or the tab is reloaded, add the same files again and each continues where it stopped. **Cancel all** (or a row's **Cancel**) deletes the partial uploads. The page switches between English and Arabic (right-to-left) with the link at the top.

Notes:
- The page itself contains no secrets and is served without a key; every action still needs the key. The key you type is the master key, so use this page yourself (or for trusted staff), and let end users upload through your main server instead (next section).
- It is part of the single-page app in `frontend/` (built to `app/web/dist/`). The file checksum is calculated in a background Web Worker (WebAssembly, about 250 MB/s; a plain-JavaScript fallback is built in) **while the file uploads**, and is sent with the final `complete` call, so there is no waiting before the first byte. To rebuild the WebAssembly module see `tools/build_wasm.sh` (optional). The pages load the Inter font from Google Fonts, so they need internet for the font only; everything else works offline.
- Browsers keep a file selection in memory only, so after a reload you choose the file again; the server-side progress is what is resumed.

## Catalogue, thumbnails and dashboard

Set `VIDEO_UPLOAD_MONGO_URI=mongodb://127.0.0.1:27017` to record every upload in MongoDB (database `video_upload`, collection `videos`). That enables:

- **`GET /api/v1/uploads`**: every upload in any state (uploading with live progress, complete, aborted, expired, rejected, deleted), with `status`, `q`, `sort`, `order`, `limit`, `skip` (master key).
- **Thumbnails** with ffmpeg, made in the background when an upload completes: `GET|POST /api/v1/videos/{id}/thumbnail`. Needs `ffmpeg` and `ffprobe` installed.
- **Navigation**: both pages share a top bar: **Upload**, **Videos**, **WhatsApp queue** (only when WhatsApp is on), **Connect WhatsApp** (the setup page, see below), a WhatsApp status pill, an **API key** button (the field folds away once the key works) and the language switch. Buttons are icons now — hover any button to see what it does. Filters and the current view live in the address bar (`/dashboard/videos?status=complete`, `/dashboard/queue?status=failed`), so the back button and bookmarks work (old `dashboard#videos`-style bookmarks still land on the right view). After uploads finish, **View videos** opens the dashboard.
- **Dashboard** at **`http://<server-ip>:8000/dashboard`**: thumbnails, progress, search, filter, play, download, rename, new thumbnail, delete.
- `POST /api/v1/videos/{id}/link` (signed 5-minute link used by Play/Download), `PATCH /api/v1/videos/{id}` (rename), `DELETE /api/v1/videos/{id}`.

Uploading and downloading do not depend on MongoDB: if it is down the server keeps working, pauses catalogue writes and re-syncs from disk when it returns. Videos uploaded before you added MongoDB are imported at start-up. Details and field list: `API_GUIDE.md`.

### Thumbnails not appearing (Windows and others)

1. Open `http://localhost:8000/health`. If it shows `"ffmpeg": false`, the server cannot find ffmpeg. The server log also prints a warning at start-up.
2. Install ffmpeg, then **close the terminal and open a new one** (a terminal only sees PATH changes made before it was opened):
   - Windows: `winget install Gyan.FFmpeg` (or `choco install ffmpeg`, or unzip a build from gyan.dev and add its `bin` folder to PATH). Check with `where ffmpeg` and `ffmpeg -version`.
   - macOS: `brew install ffmpeg`. Linux: `sudo apt install ffmpeg`.
3. Or give the full paths instead of using PATH.
   - PowerShell: `$env:VIDEO_UPLOAD_FFMPEG="C:\ffmpeg\bin\ffmpeg.exe"; $env:VIDEO_UPLOAD_FFPROBE="C:\ffmpeg\bin\ffprobe.exe"`
   - cmd: `set VIDEO_UPLOAD_FFMPEG=C:\ffmpeg\bin\ffmpeg.exe`
4. Restart the server. Videos that were uploaded while ffmpeg was missing get their thumbnails automatically at start-up. You can also press **Thumbnail** on a card in the dashboard.
5. If a thumbnail still fails, hover over the "Preview unavailable" text in the dashboard (or read `thumbnail_error` in the MongoDB document): it holds ffmpeg's own error message.

## Sending videos on WhatsApp (WAHA)

The server sends a finished video to a WhatsApp number through [WAHA](https://waha.devlike.pro) (WhatsApp HTTP API). WAHA runs in Docker and holds the WhatsApp login; this server only makes HTTP calls, so it works on **any Python 3.9+** and needs no native libraries (no `libmagic`, no Neonize). The server is a *linked device* of one phone, like WhatsApp Web.

**1. Start WAHA** (Docker Desktop must be running):
```bash
docker run -d --name waha -p 3000:3000 \
  -e WAHA_API_KEY=choose-a-long-secret -e WHATSAPP_DEFAULT_ENGINE=NOWEB \
  -v "$PWD/waha-sessions:/app/.sessions" devlikeapro/waha
```
The volume keeps the login across restarts. Check [WAHA's quick start](https://waha.devlike.pro/docs/overview/quick-start/) if a flag has changed. WAHA's own dashboard is at `http://localhost:3000/dashboard`.

**2. Start this server with WAHA** (the QR code is on the setup page once the server is up):
```bash
pip install -r requirements-waha.txt
export VIDEO_UPLOAD_WHATSAPP=1
export VIDEO_UPLOAD_WAHA_URL=http://localhost:3000
export VIDEO_UPLOAD_WAHA_API_KEY=choose-a-long-secret     # the same value as WAHA_API_KEY
python -m uvicorn app.main:app --host 0.0.0.0 --port 8000 --timeout-keep-alive 75
```
(fish: `set -x NAME value`; PowerShell: `$env:NAME="value"`.) Setting `VIDEO_UPLOAD_WAHA_URL` selects WAHA; `VIDEO_UPLOAD_WHATSAPP_BACKEND=neonize` forces the other backend. With no linked session, the server starts serving at once and logs in to WhatsApp in the background (up to 5 minutes for a scan) — the QR code is on the setup page, no longer printed in the terminal (WAHA refreshes it every ~20 s, so a new one appears there; the page itself re-fetches the code every 5 s so the one on screen is never stale). The server keeps watching the WAHA session after start-up, so a scan done any other way (or a session that appears after a WAHA restart) is noticed within seconds — no Connect press or restart needed. On the phone: **WhatsApp > Settings > Linked devices > Link a device**. The session lives in WAHA, so the QR is needed **only the first time**. You can also scan the QR in WAHA's dashboard, or get a pairing code instead: `python -m app.whatsapp login --phone 9665XXXXXXXX`.

**Setup page: `http://<server-ip>:8000/whatsapp`.** The same QR code, in the browser instead of the terminal: open the page from any device on the network, enter the API key, and scan the code with the phone. It polls the connection every 2 s and refreshes the code while it waits. If the code never appears, press the link button to start a login; if the phone is already linked the page says so and offers Disconnect. Behind it: `GET /api/v1/whatsapp/qr` (master key; the PNG, `404` when there is no code to show, `409` when already connected), `POST /api/v1/whatsapp/connect` (master key; `202`, starts a login in the background) and `POST /api/v1/whatsapp/logout` (master key; unlinks the phone). With Neonize the code is drawn from the pairing string the backend reports, so the page works for both backends.

- **Videos go to WAHA as a signed download link** whenever one can be built. Set `VIDEO_UPLOAD_PUBLIC_URL` to this server's address *as WAHA sees it* and the server gives WAHA a link instead of pushing the file as base64 (a third bigger and slower) — valid for 10 minutes when the WhatsApp-ready copy is already built (it usually is: the server pre-builds it when the upload completes, `VIDEO_UPLOAD_WHATSAPP_PREWARM=1`, and again when a send is queued), or long enough to cover the conversion when it is not. WAHA in Docker on a Mac or Windows: `http://host.docker.internal:8000`; on Linux add `--add-host=host.docker.internal:host-gateway` to `docker run`; WAHA on another machine: this server's LAN address. Without a public URL, files up to 35 MB still go inline and larger ones are refused with a clear message. Small images still go inline.
- **WAHA's NOWEB (or GOWS) engine is lighter and faster for media than WEBJS.** The compose file in `deploy/` already uses NOWEB; if you run WAHA another way, set `WHATSAPP_DEFAULT_ENGINE=NOWEB` (or `GOWS`).
- **"Cannot reach WAHA"**: the container is not running, or the URL is wrong (`docker ps`).
- **"WAHA refused the API key"**: `VIDEO_UPLOAD_WAHA_API_KEY` must equal the container's `WAHA_API_KEY`.
- **WAHA says it refused to send (4xx)**: the message from WAHA is shown. If it says media sending is not available, your WAHA image/edition does not include it; see WAHA's docs for what each edition supports.
- **Login fails or times out:** the app still starts with WhatsApp disabled and a warning in the log. `VIDEO_UPLOAD_WHATSAPP_REQUIRED=1` makes it refuse to start instead.
- Stopping this server does **not** unlink WhatsApp. To unlink: `python -m app.whatsapp logout`, or remove the device on the phone.
- Several WAHA sessions are possible with `VIDEO_UPLOAD_WAHA_SESSION=name`; this server uses one.

### Neonize instead (no Docker)

Set `VIDEO_UPLOAD_WHATSAPP=1` without `WAHA_URL`. Needs Python **3.10+**, `pip install -r requirements-whatsapp.txt`, and on macOS `brew install libmagic` (otherwise `ImportError: failed to find libmagic`); on Windows the `python-magic-bin` package. The session is saved in `data/whatsapp/session.db`; `python -m app.whatsapp login` pairs ahead of time. Neonize loads the whole file into memory.

### Sending many videos: the queue

Sending is **queued**: one request can add any number of videos for one or several numbers, and background workers send them **several at a time** — different numbers in parallel, one person's videos in order — with a short pause between sends (`VIDEO_UPLOAD_WHATSAPP_QUEUE_DELAY`, default 1 s). How many run at once is `VIDEO_UPLOAD_WHATSAPP_WORKERS` (default 5 on WAHA, 1 on Neonize, max 10). To also send several videos to the **same number at the same time**, set `VIDEO_UPLOAD_WHATSAPP_PARALLEL_SAME_NUMBER=1` — faster for a batch to one person, but the videos may then arrive in any order. Close the page or the client: the queue keeps running, and it is saved in `data/whatsapp/queue.db`, so waiting jobs survive a restart. A finished job records how long each stage took (`timings`: check / convert / send, in seconds), shown in the queue — so a slow send shows where the time went.

In the dashboard, tick the videos you want (or **Select this page**), press **Send on WhatsApp…**, type the numbers (one per line or separated by commas) and an optional message. The **WhatsApp queue** tab (with a badge for waiting jobs) shows each job live; click a status tile to filter (waiting #, sending, sent, not sent, check WhatsApp) with **Cancel** for waiting jobs and **Retry** for the others. The button on a single video uses the same queue. The queue tab also has **Pause queue** / **Resume queue** and **Retry failed** (re-queues every failed job at once; `unconfirmed` jobs are never bulk-retried — check WhatsApp first, then retry those one by one).

API (master key; full details in `API_GUIDE.md`):
```bash
curl -X POST http://localhost:8000/api/v1/whatsapp/send -H "X-API-Key: $KEY" -H "Content-Type: application/json" \
     -d '{"to": ["+966501234567", "0551112222"], "video_ids": ["<id1>", "<id2>", "<id3>"], "caption": "Villas"}'
# 202 -> {"batch_id": "...", "queued": 6, "jobs": [...]}      (3 videos x 2 numbers; each person's videos in order)
curl http://localhost:8000/api/v1/whatsapp/queue -H "X-API-Key: $KEY"                       # counts + jobs
curl -X POST http://localhost:8000/api/v1/whatsapp/jobs/7/cancel -H "X-API-Key: $KEY"      # a waiting job
curl -X POST http://localhost:8000/api/v1/whatsapp/jobs/7/retry  -H "X-API-Key: $KEY"      # failed / unconfirmed / cancelled
curl -X POST http://localhost:8000/api/v1/whatsapp/queue/retry-failed -H "X-API-Key: $KEY"  # every failed job at once
curl -X POST http://localhost:8000/api/v1/whatsapp/queue/pause -H "X-API-Key: $KEY" -H "Content-Type: application/json" -d '{"paused": true}'  # pause / resume
curl -X POST http://localhost:8000/api/v1/whatsapp/queue/cancel  -H "X-API-Key: $KEY"      # every waiting job
```

**Text messages and groups (new in v29).** `POST /api/v1/whatsapp/send-text` sends a plain text message at once (not queued) to a phone, a group, or a LID — the three `to` forms are a phone number (`+966501234567`, or `0501234567` with the country code, optional `@c.us` suffix), a group id (`120363…@g.us`, dashed form allowed), or a LID (`123…@lid`, how WAHA's NOWEB engine addresses DMs). Groups and LIDs pass through unchanged; text is at most 20000 characters. `GET /api/v1/whatsapp/groups` lists the groups this account is in. Both work on WAHA and on Neonize.
```bash
curl -X POST http://localhost:8000/api/v1/whatsapp/send-text -H "X-API-Key: $KEY" -H "Content-Type: application/json" \
     -d '{"to": "+966501234567", "text": "The villa is ready to view"}'   # -> {"message_id": "...", "to": "…4567"}
curl -X POST http://localhost:8000/api/v1/whatsapp/send-text -H "X-API-Key: $KEY" -H "Content-Type: application/json" \
     -d '{"to": "120363012345678@g.us", "text": "New listing just in"}'    # -> {"message_id": "...", "to": "120363012345678@g.us"}
curl http://localhost:8000/api/v1/whatsapp/groups -H "X-API-Key: $KEY"                       # -> {"groups": [{"id": "...@g.us", "name": "..."}]}
```

How it behaves:
- **All-or-nothing request.** If any number or video is invalid, nothing is queued (`400` / `404` / `413` says which). At most `VIDEO_UPLOAD_WHATSAPP_BATCH_MAX` (default 50) sends per request (numbers x videos).
- **No double sends from a double click.** The same video for the same number is not queued again while it is still waiting or being sent.
- **WhatsApp down?** Jobs wait (the dashboard says *paused*) and continue when it reconnects.
- **Statuses:** `queued`, `sending`, `sent`, `failed` (nothing was sent: bad number, not on WhatsApp, video deleted, WAHA refused), `unconfirmed`, `cancelled`.
- **`unconfirmed` is never retried automatically.** It means the send broke part-way, or the server stopped during it, so the video *may* have arrived. Check WhatsApp, then press Retry only if it did not.
- A send in progress cannot be cancelled. Finished jobs (and the numbers stored with them) are deleted after 30 days. The API and dashboard only ever show numbers masked.

**Send one video right away (no queue):** the API call below waits until the video is sent and returns the result.
```bash
curl -X POST http://localhost:8000/api/v1/videos/<id>/whatsapp -H "X-API-Key: $KEY" -H "Content-Type: application/json" \
     -d '{"to": "+966501234567", "caption": "Villa tour"}'
```

Behaviour you should know (both backends):
- **Videos are converted so WhatsApp plays them.** WhatsApp shows a *video* message only for MP4 with H.264 video and AAC audio. Other files (an iPhone/Mac `.mov`, HEVC, WebM...) are accepted by WAHA but never appear on the phone. So before sending as video the server checks the file with ffprobe: a ready MP4 is sent as is; H.264 in another container is repackaged to MP4 (seconds); anything else is re-encoded to H.264/AAC (it can take minutes for a long video, and the job shows "Sending…" meanwhile). A video that also needs to shrink to fit WhatsApp's 180 MB video cap is encoded **once** at the bitrate the cap allows, instead of a transcode followed by a resize. The copy is kept in `data/whatsapp/convert/` for 3 days, so sending the same video again is instant; the original is never changed. The WhatsApp-ready copy is built in the background as soon as an upload completes (`VIDEO_UPLOAD_WHATSAPP_PREWARM=1`, the default) and again when a send is queued, so a later send starts with the conversion already done; failures are only logged and never affect the upload. Re-encodes are capped at 720p (`VIDEO_UPLOAD_WHATSAPP_TARGET_HEIGHT`) and use CRF 28 on libx264 (`VIDEO_UPLOAD_WHATSAPP_CRF`); on a Mac or an NVIDIA machine the server uses the hardware H.264 encoder when one works (`VIDEO_UPLOAD_FFMPEG_ENCODER=auto`, falling back to libx264) — the log says which encoder each conversion used. If conversion fails (or ffmpeg is missing) the video is sent as a **document** and the queue shows a note. Documents are never converted. `VIDEO_UPLOAD_WHATSAPP_CONVERT=0` turns this off.
- Numbers may be written `+966 50 123 4567`, `00966…`, or with Arabic digits. With `VIDEO_UPLOAD_WHATSAPP_COUNTRY_CODE=966`, `0501234567` also works.
- The server first checks that the number is on WhatsApp; if not, nothing is sent (`422`).
- **Connection and sending rules.** The top of the WhatsApp queue tab shows the connection (state, linked account masked, WAHA or Neonize, last problem) and the active rules: video limit, maximum size, pause between messages, MP4 conversion, and whether `VIDEO_UPLOAD_PUBLIC_URL` is set (it warns when large files would be refused). These are read-only and show the environment variable that controls each one; the same values are in `GET /api/v1/whatsapp/status`. The send dialog has a live count of numbers, a warning for entries that do not look like phone numbers, a message counter, a *Send as* switch (Automatic / Video / Document, the API's `as_document`) and a summary such as *2 videos × 3 numbers = 6 messages*.
- **Progress and notifications.** A job that is being sent shows a progress bar in the queue tab: converting, then *Uploading N %* (inline sends), or *WhatsApp is downloading the video* (large files WAHA fetches itself: no percentage is possible). A toast appears on any dashboard tab when a send finishes, fails or needs checking. The same information is in the API: `GET /api/v1/whatsapp/queue` and `/api/v1/whatsapp/jobs/{id}` give a sending job `progress: {stage, fraction}` (`fraction` is 0 to 1, or `null` when the stage has no byte count). `fraction` 1 means WAHA has the file and WhatsApp is still processing it.
- Videos up to `VIDEO_UPLOAD_WHATSAPP_VIDEO_MAX_MB` (default 180) are sent as playable videos; **larger ones are re-encoded smaller to fit** (same file, no preview loss beyond the resize). Anything over `VIDEO_UPLOAD_WHATSAPP_MAX_MB` (default 2000, WhatsApp's own cap) is refused with `413` and a message to use Download instead. With WAHA the file is sent to the container inline (base64, streamed, so this server does not hold it in memory; WAHA itself does).
- **A send is never retried automatically.** A `502` from a connection error or WAHA 5xx means the video may or may not have arrived: check WhatsApp before sending again. A 4xx refusal from WAHA says "Nothing was sent".
- Sends to different numbers run in parallel (up to `VIDEO_UPLOAD_WHATSAPP_WORKERS`); one person's videos go out in order. The number in responses and the database is masked (last four digits).
- Use it only for people who expect your message. This is an unofficial WhatsApp Web link, and WhatsApp can restrict accounts that send unsolicited messages. Set `VIDEO_UPLOAD_API_KEY`: the dashboard can send from your account.

## Downloading finished videos (server to server)

`GET|HEAD /api/v1/videos/{upload_id}/download` streams a finished video and `GET /api/v1/videos/{upload_id}` returns its metadata. Both need the master key, so they are for your main server, which checks who may see a video and streams it on. Full details, status codes and a proxy sketch are in `API_GUIDE.md`.

- The `upload_id` from the upload is the reference. It is looked up in `registry/`, a permanent record written when an upload completes; the file path is never taken from the request.
- Only files that completed through this service can be downloaded. Symlinks, directories, path separators and files whose size changed are refused.
- Large files stream in 1 MiB chunks with `Range` support (resume, seeking).
- **Back up `registry/` together with `videos/`.** Upgrading from a version without it: uploads whose staging record still exists are registered on first start; the log lists any other files in `videos/`, which cannot be downloaded.

## Using it behind your main server

```
client ──► main server ──► upload server      (main server asks for an upload with the master key)
client ◄── upload_id + token + url ◄──┘
client ───────────────────► upload server     (video bytes go direct, using only the per-upload token)
client ──► main server "done" ──► upload server (main server verifies)
```

- The **master key** (`VIDEO_UPLOAD_API_KEY`) stays on your main server. It is the only credential that can create uploads or list videos.
- The client gets a **per-upload token** (`X-Upload-Token`) that works for that single upload only.
- `main_server_example.py` is a runnable main server; `client_example.py --backend` is a client for it. See `API_GUIDE.md` for the full routes, a Laravel version, and a browser client.

## Configuration (environment variables)

| Variable | Default | Meaning |
|---|---|---|
| `VIDEO_UPLOAD_API_KEY` | *(unset = open, warns at startup)* | Required in the `X-API-Key` header; must be at least 32 characters. With no key, the server refuses to start on a non-loopback address (see `HOST` / `ALLOW_NO_AUTH`) |
| `VIDEO_UPLOAD_HOST` | `127.0.0.1` | The address the server binds to — set it to the same host you pass to uvicorn |
| `VIDEO_UPLOAD_ALLOW_NO_AUTH` | off | `1` lets a non-loopback host run with no API key (only if you mean it) |
| `VIDEO_UPLOAD_LINK_SECRET` | *(unset = the master key signs links)* | Separate secret for signing download links (`POST /api/v1/videos/{id}/link` and the WAHA links), so a leaked link never exposes the master key |
| `VIDEO_UPLOAD_READONLY_KEY` | *(none)* | Optional second key that may call GET routes only (lists, thumbnails, downloads); it can never upload, delete, rename or send |
| `VIDEO_UPLOAD_DISABLE_DOCS` | `1` | `0` enables `/api/v1/docs`, `/api/v1/redoc` and `/api/v1/openapi.json` |
| `VIDEO_UPLOAD_LEGACY_REDIRECTS` | `1` | Since v40 the API lives under `/api/v1` and the pages at `/dashboard`, `/upload`, `/whatsapp`. `1` answers the old root API paths and `/v1/front-end/*` pages with a `308` redirect to the new paths (method, body and query string preserved), so existing clients and signed links keep working. `0` turns the redirects off (old paths answer `404`). The redirects are removed one release after the 41 Real Estate app moves to `/api/v1` |
| `VIDEO_UPLOAD_ACCEL_REDIRECT_PREFIX` | *(off)* | e.g. `/internal`: downloads return an empty 200 with `X-Accel-Redirect` to this prefix + the file's internal path, so the reverse proxy serves the bytes (authorization still happens in Python first) |
| `VIDEO_UPLOAD_DATA_DIR` | `./data` | Holds `staging/` and `videos/` (keep both on one disk) |
| `VIDEO_UPLOAD_MAX_UPLOAD_GB` | `20` | Largest accepted file |
| `VIDEO_UPLOAD_MIN_FREE_GB` | `2` | Disk space kept free after reserving room for all active uploads |
| `VIDEO_UPLOAD_STALE_HOURS` | `24` | Idle unfinished uploads older than this are deleted |
| `VIDEO_UPLOAD_CLEANUP_INTERVAL_MINUTES` | `10` | How often the sweep runs |
| `VIDEO_UPLOAD_WRITE_BUFFER_MB` | `4` | Bytes buffered per disk write |
| `VIDEO_UPLOAD_CHUNK_MB` | `16` | Chunk size suggested to clients (server accepts any size) |
| `VIDEO_UPLOAD_ALLOWED_EXTENSIONS` | `.mp4,.m4v,.mov,.mkv,.webm,.avi` | Accepted extensions |
| `VIDEO_UPLOAD_VERIFY_FFPROBE` | `1` | `1` = also require `ffprobe` to read the file (skipped if not installed) |
| `VIDEO_UPLOAD_MONGO_URI` | *(none)* | MongoDB connection string; enables the catalogue, `GET /api/v1/uploads` and the dashboard |
| `VIDEO_UPLOAD_MONGO_DB` / `VIDEO_UPLOAD_MONGO_COLLECTION` | `video_upload` / `videos` | Where the catalogue is stored |
| `VIDEO_UPLOAD_FFMPEG` / `VIDEO_UPLOAD_FFPROBE` | `ffmpeg` / `ffprobe` | Programs used for thumbnails and probing (name on PATH or full path) |
| `VIDEO_UPLOAD_YTDLP` | `yt-dlp` | Program used to download videos from links (name on PATH or full path); when it is missing, link downloads answer `503` |
| `VIDEO_UPLOAD_THUMBNAIL_WIDTH` | `1080` | Thumbnail width in pixels (9:16 portrait cover) |
| `VIDEO_UPLOAD_THUMBNAIL_HEIGHT` | `1920` | Thumbnail height in pixels |
| `VIDEO_UPLOAD_WHATSAPP` | off | `1` enables WhatsApp sending and the terminal login at start-up |
| `VIDEO_UPLOAD_WAHA_URL` | *(none)* | WAHA address, e.g. `http://localhost:3000`; setting it selects the WAHA backend |
| `VIDEO_UPLOAD_WAHA_API_KEY` | *(none)* | Same value as WAHA's `WAHA_API_KEY` |
| `VIDEO_UPLOAD_WAHA_SESSION` | `default` | WAHA session name |
| `VIDEO_UPLOAD_PUBLIC_URL` | *(none)* | This server's address as WAHA sees it; lets WAHA download videos as links |
| `VIDEO_UPLOAD_WHATSAPP_BACKEND` | `waha` if `WAHA_URL` set, else `neonize` | Force `waha` or `neonize` |
| `VIDEO_UPLOAD_WHATSAPP_REQUIRED` | off | `1` = do not start if the WhatsApp login fails |
| `VIDEO_UPLOAD_WHATSAPP_SESSION` | `data/whatsapp/session.db` | Neonize only: where the linked-device session is saved |
| `VIDEO_UPLOAD_WHATSAPP_LOGIN_TIMEOUT` | `300` | Seconds start-up waits for the QR code to be scanned |
| `VIDEO_UPLOAD_WHATSAPP_PHONE` | *(none)* | Your own number: show a pairing code instead of a QR |
| `VIDEO_UPLOAD_WHATSAPP_COUNTRY_CODE` | *(none)* | Added to numbers written with a leading 0, e.g. `966` |
| `VIDEO_UPLOAD_WHATSAPP_VIDEO_MAX_MB` / `_MAX_MB` | `180` / `2000` | Largest playable video / largest file that may be sent at all |
| `VIDEO_UPLOAD_WHATSAPP_WORKERS` | `5` on WAHA, `1` on Neonize | Queue workers sending at the same time (different numbers in parallel; 1–10) |
| `VIDEO_UPLOAD_WHATSAPP_PARALLEL_SAME_NUMBER` | `0` | `1` (any nonzero number) sends several videos to the same number at once too (they may arrive in any order) |
| `VIDEO_UPLOAD_WHATSAPP_BATCH_MAX` | `50` | Most sends one request may add (recipients x videos) |
| `VIDEO_UPLOAD_WHATSAPP_PREWARM` | `1` | Build the WhatsApp-ready copy as soon as an upload completes, so a later send starts with the conversion already done (failures only logged) |
| `VIDEO_UPLOAD_FFMPEG_ENCODER` | `auto` | H.264 encoder for conversions and resizes: `auto` detects `h264_videotoolbox` (macOS) or `h264_nvenc` (NVIDIA) with a 1-second test encode, falling back to libx264; an explicit name is used when its test encode works |
| `VIDEO_UPLOAD_WHATSAPP_TARGET_HEIGHT` | `720` | Re-encodes and resizes never make a frame taller than this (never upscales) |
| `VIDEO_UPLOAD_WHATSAPP_CRF` | `26` | Quality of the re-encode in `prepare_for_whatsapp` (libx264 only; hardware encoders use a bitrate target instead) |
| `VIDEO_UPLOAD_CORS_ORIGINS` | *(none)* | Comma-separated browser origins allowed to upload directly, e.g. `https://app.example.com` |

## Protocol

Since v40 every JSON/file endpoint lives under **`/api/v1`** (for example
`POST /api/v1/uploads`, `POST /api/v1/whatsapp/send`), the pages are at
**`/dashboard`**, **`/upload`** and **`/whatsapp`** (`/` redirects to
`/dashboard`), and `/health` answers both at the root and at
`/api/v1/health`. The old root API paths and `/v1/front-end/*` pages answer
a `308` redirect to the new paths while `VIDEO_UPLOAD_LEGACY_REDIRECTS` is
on (the default) — see the configuration table. Request/response shapes,
status codes and auth are unchanged; only the paths moved.


| Call | Purpose |
|---|---|
| `POST /api/v1/uploads` `{filename, size, sha256?}` | Start (**master key only**). Returns `upload_id`, `upload_token` and a suggested `chunk_size`. 415 bad extension, 413 too big, 507 no disk space |
| `GET /api/v1/uploads/{id}` | Returns `offset` (bytes the server has) and `busy` (a write is still finishing) |
| `PATCH /api/v1/uploads/{id}` with header `Upload-Offset: N` and the raw bytes as body | Append. 409 + the real offset if `N` is wrong. 415 if the content is not the video type its extension claims |
| `POST /api/v1/uploads/{id}/complete` (optional `{"sha256": "…"}`) | Verify size, SHA-256 (declared at create or here), format; move into `videos/`. 422 if corrupted. Safe to call twice |
| `DELETE /api/v1/uploads/{id}` | Abort and delete the partial file |
| `GET /api/v1/videos` | List finished files |
| `GET /health` | Liveness. Without a valid key it answers only `{"status": "ok"}`; with the master or read-only key it also reports free disk space, `auth_required`, ffmpeg/ffprobe, the catalogue and WhatsApp |

You can send the whole file in a single `PATCH`, or many chunks. Plain `curl` works:

```bash
SIZE=$(stat -f%z movie.mp4 2>/dev/null || stat -c%s movie.mp4)       # macOS || Linux
SHA=$(shasum -a 256 movie.mp4 | cut -d' ' -f1)      # optional here; may instead be sent to /complete
ID=$(curl -s -H "X-API-Key: $KEY" -H 'Content-Type: application/json' \
      -d "{\"filename\":\"movie.mp4\",\"size\":$SIZE,\"sha256\":\"$SHA\"}" \
      http://<ip>:8000/api/v1/uploads | python3 -c 'import sys,json;print(json.load(sys.stdin)["upload_id"])')
curl -H "X-API-Key: $KEY" -H 'Upload-Offset: 0' -X PATCH --data-binary @movie.mp4 http://<ip>:8000/api/v1/uploads/$ID
curl -H "X-API-Key: $KEY" -X POST http://<ip>:8000/api/v1/uploads/$ID/complete
```

## Design notes

- **The `.part` file's size is the offset.** There is no separate counter to get out of sync after a crash or restart.
- **One writer per upload.** A second concurrent `PATCH` gets 409 instead of interleaving bytes.
- **Dropped connections keep their progress.** On disconnect the server flushes what it received and fsyncs; the client resumes from `GET /api/v1/uploads/{id}`. The client treats a 409 as "use the server's offset".
- **Cheap early rejection.** The first 16 bytes are checked before anything is written; an `.exe` renamed to `.mp4` never touches the disk.
- **Hashing happens at `/complete`** by re-reading the file, so it works across restarts. For a multi-GB file this takes roughly as long as reading it from disk; the call blocks until done.
- **Filenames** are reduced to a safe basename (Arabic and other Unicode letters are kept) and the stored name gets a short id suffix, so two uploads of `clip.mp4` never collide.

## If you put nginx (or another proxy) in front

The proxy, not Uvicorn, usually kills big uploads. For the upload location set `client_max_body_size 0;` (or the largest chunk), `proxy_request_buffering off;` and a generous `proxy_read_timeout`. Chunked uploads from the included client stay small enough to avoid most of this.

**Let the proxy serve downloads.** With `VIDEO_UPLOAD_ACCEL_REDIRECT_PREFIX=/internal`, a download is an empty 200 with `X-Accel-Redirect: /internal/videos/<stored file>` (or `/internal/whatsapp/convert/<name>.wa.mp4` for the WhatsApp copy) instead of Python streaming the bytes — authorization is still checked in Python first, and the proxy handles `Range` requests. In nginx, map the prefix to the data directory:

```nginx
location /internal/ {
    internal;
    alias /path/to/data/;
}
```

## Secure setup

The defaults are the safe ones (docs off, a key required on a non-loopback
address, a read-only key for dashboards, failed logins rate-limited). To put
the server on the internet behind a domain, use the files in `deploy/`:

- **`deploy/Caddyfile`** — Caddy as a TLS reverse proxy to `127.0.0.1:8000`
  (automatic certificates; replace `example.com` with your domain). Large
  request bodies are allowed and uploads stream through without buffering.
- **`deploy/docker-compose.waha.yml`** — WAHA bound to `127.0.0.1:3000` only,
  with `WAHA_API_KEY` from the environment and the NOWEB engine.

```bash
WAHA_API_KEY=<a-long-random-key> docker compose -f deploy/docker-compose.waha.yml up -d
caddy run --config deploy/Caddyfile
```

Checklist:

- `VIDEO_UPLOAD_API_KEY` is at least 32 random characters, and it is **not**
  the same value as `VIDEO_UPLOAD_WAHA_API_KEY`.
- `VIDEO_UPLOAD_LINK_SECRET` is set to a different random value, so download
  links are not signed with the master key.
- `VIDEO_UPLOAD_HOST` matches the host you pass to uvicorn; the app itself
  only listens on `127.0.0.1` and Caddy is the only way in.
- `VIDEO_UPLOAD_DISABLE_DOCS` stays `1` (the default) unless you need the
  interactive docs.
- After 10 failed authentications from one IP in 5 minutes, the server
  answers `429` with a `Retry-After` for 5 minutes — that covers the API key,
  upload tokens and signed links.
- Every response carries `X-Content-Type-Options: nosniff`,
  `X-Frame-Options: DENY` and `Referrer-Policy: no-referrer`, and the browser
  pages carry a strict Content-Security-Policy (`script-src 'self'`, no
  `unsafe-inline`/`unsafe-eval` — the app uses zero inline styles/scripts;
  only LumenStudio, a hand-written page, gets a per-response nonce). React
  escapes all rendered text; no filename, caption or contact name is ever
  inserted through `innerHTML`.

## Front-end development

The shipped front-end is a TypeScript single-page app in `frontend/`
(React 18 + React Router + TanStack Query, plain CSS — no component
library), built to `index.html` + content-hashed assets in
`app/web/dist/` and served at `/dashboard` (overview, videos, queue,
contacts, thumbnails, dispatcher), `/upload` and `/whatsapp`. The
server needs no Node — it serves only the built files, which ship in
the zip. To work on it:

```bash
cd frontend
npm install
npm run dev     # Vite dev server on http://localhost:5173; /api/v1 is
                # proxied to localhost:8000, so run the Python server
                # separately — no CORS needed
npm run build   # type-checks (tsc), then builds to ../app/web/dist/
npm test        # Vitest (API client, shell, dialogs, dropdown, ...)
```

See `frontend/README.md` for the details, including why plain CSS and
the conventions (one typed API client, EN/AR string tables where a
missing Arabic string is a compile error, zero inline styles so the
strict CSP holds).

Old addresses keep working: `/v1/front-end/*` and the root API paths
308-redirect while `VIDEO_UPLOAD_LEGACY_REDIRECTS` is on (the default;
removed one release after the 41 Real Estate app moves to `/api/v1`),
the v41-v44 preview paths under `/app` 308 to the real paths, and
legacy `dashboard#videos`-style hash bookmarks land on the matching
view.

## Tests

```bash
pip install -r requirements-dev.txt
pytest
```

Covers single and chunked uploads, resume, idempotent complete, auth, bad extension, oversize, fake video content, wrong offset, over-length body, hash mismatch, disk-space refusal, abort, filename sanitising and the cleanup job.

## Limits

- State lives on local disk and in-process locks, so run **one** Uvicorn worker (the default).
- No TLS. Fine on a trusted LAN; do not expose the port to the internet.
- The master key is one shared secret: keep it on your main server and never ship it in a client. End users only ever receive per-upload tokens; who is allowed to upload is decided by your main server.


## Saved WhatsApp recipients

The WhatsApp queue's SQLite database (`VIDEO_UPLOAD_WHATSAPP_QUEUE_DB`, normally in the app data
directory) now also stores a durable `contacts` table. Normalized international phone numbers are
saved independently of send-job history, so they remain available after old queue jobs are purged.
A recipient name is optional. The dashboard's WhatsApp send dialog includes an optional contact
name; submitting a send saves the normalized number and, when provided, its name.

Authenticated management endpoints:
- `GET /api/v1/whatsapp/contacts` — list saved recipients (full numbers are returned only to the master-key dashboard).
- `POST /api/v1/whatsapp/contacts` — save/update `{ "phone": "+966501234567", "name": "Optional name" }`.

The standalone LumenStudio product carousel (a hand-written page, not part of the SPA) is served at **`/lumenstudio`** from `app/web/lumenstudio.html`.
