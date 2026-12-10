// The ONLY place API URLs are built in the SPA. Everything API-shaped goes
// through the typed helpers below; components never hard-code a path prefix.
//
// Paths are given relative to the API base ("whatsapp/status"). A path that
// starts with "/" is treated as server-absolute and used as-is: the server
// returns absolute paths (thumbnail_url, signed download links) that already
// carry the prefix and must never be double-prefixed.
//
// The API key lives in memory + sessionStorage ("vu-key", the same key the
// legacy app uses, so a saved value carries over). It is sent as X-API-Key,
// never put in a URL, and never logged. The server ignores the header when
// no API key is configured, so sending a stored key unconditionally is safe.
//
// Errors: a non-2xx response throws ApiError(status, detail), where detail
// is the JSON body's "detail" string when present, else "" (a non-JSON
// error body must not crash the client). A network failure (fetch rejects:
// server down, connection refused) throws ApiError(0, "") — the legacy app
// used Error("net") for this; status 0 keeps one error type for TanStack
// Query callers, which can branch on `error.status === 0` for "cannot reach
// the server" and `error.status === 401` for "key not accepted".

export const API_BASE = "/api/v1";

const KEY_STORAGE = "vu-key";

export class ApiError extends Error {
  readonly status: number;
  readonly detail: string;

  constructor(status: number, detail: string) {
    super(detail || `api ${status}`);
    this.name = "ApiError";
    this.status = status;
    this.detail = detail;
  }
}

export function getApiKey(): string {
  try {
    return sessionStorage.getItem(KEY_STORAGE) ?? "";
  } catch {
    return "";
  }
}

export function setApiKey(value: string): void {
  const trimmed = value.trim();
  try {
    if (trimmed) sessionStorage.setItem(KEY_STORAGE, trimmed);
    else sessionStorage.removeItem(KEY_STORAGE);
  } catch {
    // Storage unavailable (private mode etc.): the key simply won't persist.
  }
}

function resolveUrl(path: string): string {
  return path.startsWith("/") ? path : `${API_BASE}/${path}`;
}

/** Absolute URL for a path relative to the API base (XHR / <img> use). */
export function apiUrl(path: string): string {
  return resolveUrl(path);
}

/**
 * TikTok thumbnail proxy URL. The image loads same-origin through the
 * server (allowlisted to TikTok's CDNs, no key — an <img> cannot send
 * X-API-Key), never hotlinked from the CDN host.
 */
export function tiktokThumbnailUrl(thumbnail: string): string {
  return resolveUrl(`tiktok/thumbnail?url=${encodeURIComponent(thumbnail)}`);
}

async function request<T>(method: string, path: string, body?: unknown): Promise<T> {
  const headers: Record<string, string> = {};
  const key = getApiKey().trim();
  if (key) headers["X-API-Key"] = key;
  const init: RequestInit = { method, headers };
  if (body !== undefined) {
    headers["Content-Type"] = "application/json";
    init.body = JSON.stringify(body);
  }

  let res: Response;
  try {
    res = await fetch(resolveUrl(path), init);
  } catch {
    throw new ApiError(0, "");
  }

  if (!res.ok) {
    let detail = "";
    try {
      const parsed: unknown = await res.json();
      if (parsed && typeof parsed === "object" && "detail" in parsed) {
        const d = (parsed as { detail: unknown }).detail;
        if (typeof d === "string") detail = d;
        else if (d && typeof d === "object" && "message" in d) {
          const m = (d as { message: unknown }).message;
          if (typeof m === "string") detail = m;
        }
      }
    } catch {
      // Non-JSON error body: detail stays "".
    }
    throw new ApiError(res.status, detail);
  }

  if (res.status === 204) return undefined as T;
  try {
    return (await res.json()) as T;
  } catch {
    return undefined as T;
  }
}

export function apiGet<T>(path: string): Promise<T> {
  return request<T>("GET", path);
}

export function apiPost<T>(path: string, body?: unknown): Promise<T> {
  return request<T>("POST", path, body);
}

export function apiPatch<T>(path: string, body?: unknown): Promise<T> {
  return request<T>("PATCH", path, body);
}

export function apiDelete<T>(path: string): Promise<T> {
  return request<T>("DELETE", path);
}

// ---- server shapes -------------------------------------------------------

export interface Health {
  status: string;
  free_bytes?: number;
  auth_required?: boolean;
  ffmpeg?: boolean;
  ffprobe?: boolean;
  catalogue?: boolean;
  whatsapp?: string;
}

export interface WhatsAppStatus {
  enabled: boolean;
  state: string;
  connected: boolean;
  backend?: string;
  account?: string | null;
  error?: string | null;
  // Dashboard sending-rules fields (present when WhatsApp is enabled).
  video_max_bytes?: number;
  max_bytes?: number;
  convert?: boolean;
  queue_delay_seconds?: number;
  workers?: number;
  parallel_same_number?: boolean;
  batch_max?: number;
  public_url?: boolean;
}

// Note: unauthenticated health returns only { status: "ok" } when a key is
// configured; auth_required: false appears only when NO key is configured
// (or the request carried the right key). So "auth required" is
// health.auth_required !== false.
export function fetchHealth(): Promise<Health> {
  return apiGet<Health>("health");
}

export function fetchWhatsAppStatus(): Promise<WhatsAppStatus> {
  return apiGet<WhatsAppStatus>("whatsapp/status");
}

// WhatsApp connect page (phase e). The QR PNG is master-key only and an
// <img> cannot send X-API-Key, so it is fetched as a blob with the header
// and shown through an object URL — exactly what the legacy page did. The
// key never enters a URL. A 404 (no code waiting) / 409 (already
// connected) / 503 (disabled) surfaces as ApiError(status, "") via apiBlob.
export function fetchWhatsAppQr(): Promise<Blob> {
  return apiBlob("whatsapp/qr");
}

/** (Re)start the login in the background; 202 {status:"connecting"}. */
export function connectWhatsApp(): Promise<{ status: string }> {
  return apiPost<{ status: string }>("whatsapp/connect");
}

/** Unlink this server from the phone; returns the resulting state. */
export function logoutWhatsApp(): Promise<{ state: string }> {
  return apiPost<{ state: string }>("whatsapp/logout");
}

// ---- upload page (phase c) -----------------------------------------------
//
// The token-authenticated upload calls (probe / complete / discard) and the
// XHR chunk PATCH deliberately do NOT send X-API-Key: the legacy page sent
// only X-Upload-Token there, and the server accepts the token on its own.
// apiFetch is the low-level escape hatch for those — it still resolves the
// URL here so this file stays the only URL builder, but it adds no headers
// and does not throw on non-2xx (callers read the body, e.g. a 409 offset).

export async function apiFetch(path: string, init: RequestInit = {}): Promise<Response> {
  return fetch(resolveUrl(path), init);
}

export interface UploadSession {
  upload_id: string;
  upload_token: string;
  chunk_size: number;
  filename: string;
  size: number;
  offset: number;
  status: string;
}

export interface UploadStatus {
  upload_id: string;
  filename: string;
  size: number;
  offset: number;
  status: string;
  stored_as?: string;
  sha256?: string;
  busy?: boolean;
}

export interface UploadComplete {
  upload_id: string;
  filename: string;
  stored_as: string;
  size: number;
  offset: number;
  sha256?: string;
  status: string;
}

/** Next chunk end offset: chunk is at least 1 MiB, server size otherwise. */
export function chunkEnd(offset: number, size: number, chunkSize: number): number {
  const chunk = Math.max(1024 * 1024, chunkSize || 16 * 1024 * 1024);
  return Math.min(offset + chunk, size);
}

export interface ChunkResult {
  status: number;
  body: { offset?: number; detail?: unknown } | null;
}

/**
 * PATCH one binary chunk with the upload token + offset headers. XHR (not
 * fetch) because it reports upload progress. Resolves for every HTTP
 * status (the caller handles 200/409/errors like the legacy page);
 * rejects with Error("network") on a transport failure and
 * Error("cancelled") when the caller aborts via onXhr's handle.
 */
export function patchUploadChunk(opts: {
  uploadId: string;
  token: string;
  offset: number;
  blob: Blob;
  onProgress: (loaded: number) => void;
  onXhr?: (xhr: XMLHttpRequest) => void;
}): Promise<ChunkResult> {
  return new Promise((resolve, reject) => {
    const x = new XMLHttpRequest();
    opts.onXhr?.(x);
    x.open("PATCH", resolveUrl(`uploads/${opts.uploadId}`));
    x.setRequestHeader("X-Upload-Token", opts.token);
    x.setRequestHeader("Upload-Offset", String(opts.offset));
    x.setRequestHeader("Content-Type", "application/offset+octet-stream");
    x.upload.onprogress = (e) => {
      if (e.lengthComputable) opts.onProgress(e.loaded);
    };
    x.onload = () => {
      let body: ChunkResult["body"] = null;
      try {
        body = JSON.parse(x.responseText) as ChunkResult["body"];
      } catch {
        // not JSON: body stays null
      }
      resolve({ status: x.status, body });
    };
    x.onerror = () => reject(new Error("network"));
    x.onabort = () => reject(new Error("cancelled"));
    x.send(opts.blob);
  });
}

export interface LinkJob {
  id: string;
  url: string;
  status: string;
  title: string | null;
  percent: number | null;
  downloaded_bytes: number | null;
  total_bytes: number | null;
  size_bytes: number | null;
  error: string | null;
  upload_id: string | null;
}

export interface LinkJobs {
  jobs: LinkJob[];
  ytdlp_available: boolean;
}

export function fetchLinkJobs(): Promise<LinkJobs> {
  return apiGet<LinkJobs>("videos/from-link");
}

export function startLinkDownload(url: string): Promise<LinkJob> {
  return apiPost<LinkJob>("videos/from-link", { url });
}

export interface TikTokVideo {
  id: string;
  title: string | null;
  thumbnail: string | null;
  upload_date: string | null;
  duration: number | null;
  view_count: number | null;
  url: string;
}

export interface TikTokProfile {
  username: string;
  display_name: string | null;
  videos: TikTokVideo[];
  total: number;
  has_more: boolean;
  skipped_slideshows: number;
  cached?: boolean;
}

export function fetchTikTokProfile(
  username: string,
  limit: number,
  offset: number,
): Promise<TikTokProfile> {
  return apiPost<TikTokProfile>("tiktok/profile", { username, limit, offset });
}

export interface TikTokBatchItem {
  id: string;
  tiktok_id: string;
  url: string;
  title: string | null;
  upload_date: string | null;
  status: string;
  error: string | null;
  upload_id: string | null;
  filename: string | null;
}

export interface TikTokBatch {
  batch_id: string;
  username: string;
  status: string;
  total: number;
  counts: Record<string, number>;
  items: TikTokBatchItem[];
}

export interface TikTokDownloadResult {
  batch_id: string;
  username: string;
  status: string;
  total: number;
  skipped: number;
}

export function startTikTokDownload(body: {
  username: string;
  video_ids: string[];
  videos: { id: string; title: string | null; upload_date: string | null }[];
  name_template: string;
}): Promise<TikTokDownloadResult> {
  return apiPost<TikTokDownloadResult>("tiktok/download", body);
}

export function fetchTikTokBatch(batchId: string): Promise<TikTokBatch> {
  return apiGet<TikTokBatch>(`tiktok/batches/${batchId}`);
}

export function cancelTikTokBatch(batchId: string): Promise<unknown> {
  return apiPost(`tiktok/batches/${batchId}/cancel`);
}

// ---- dashboard (phase d) ---------------------------------------------------
//
// Typed helpers for the six dashboard views. Same rules as above: paths are
// relative to /api/v1 unless server-absolute (thumbnail_url / download_url /
// extract url already carry the prefix and pass through untouched), the key
// rides as X-API-Key, and nothing here logs or puts the key in a URL —
// including the queue SSE stream, which authenticates with the header via
// fetch (EventSource cannot send headers; the legacy dashboard did the same).

export interface UploadItem {
  upload_id: string;
  filename: string;
  title?: string | null;
  size: number;
  status: string;
  offset?: number;
  progress?: number;
  duration_seconds?: number | null;
  width?: number | null;
  height?: number | null;
  thumbnail_status?: string | null;
  thumbnail_url?: string;
  thumbnail_error?: string | null;
  download_url?: string;
  whatsapp_copy?: { size_bytes: number };
  error?: string | null;
  created_at?: string;
  updated_at?: string;
  completed_at?: string | null;
  [key: string]: unknown;
}

export interface UploadsSummary {
  counts: Record<string, number>;
  stored_bytes: number;
}

export interface UploadsPage {
  items: UploadItem[];
  total: number;
  limit: number;
  skip: number;
  summary: UploadsSummary;
  whatsapp: string;
}

export interface UploadsParams {
  limit: number;
  skip: number;
  sort: string;
  order: string;
  status?: string;
  q?: string;
}

export function fetchUploads(params: UploadsParams): Promise<UploadsPage> {
  const p = new URLSearchParams({
    limit: String(params.limit),
    skip: String(params.skip),
    sort: params.sort,
    order: params.order,
  });
  if (params.status) p.set("status", params.status);
  if (params.q) p.set("q", params.q);
  return apiGet<UploadsPage>(`uploads?${p}`);
}

export function renameVideo(uploadId: string, title: string): Promise<UploadItem> {
  return apiPatch<UploadItem>(`videos/${uploadId}`, { title });
}

export function deleteVideo(uploadId: string): Promise<void> {
  return apiDelete<void>(`videos/${uploadId}`);
}

export interface VideoLink {
  url: string;
  expires_in: number | null;
}

/** Signed 5-minute download/play link (server-absolute path + signature). */
export function fetchVideoLink(uploadId: string): Promise<VideoLink> {
  return apiPost<VideoLink>(`videos/${uploadId}/link`);
}

export function regenerateThumbnail(
  uploadId: string,
  atSeconds: number,
): Promise<{ upload_id: string; thumbnail_status: string; thumbnail_url?: string }> {
  return apiPost(`videos/${uploadId}/thumbnail?at=${encodeURIComponent(atSeconds)}`);
}

/** GET a binary body (thumbnail / extract image) with the key header. */
export async function apiBlob(path: string): Promise<Blob> {
  const headers: Record<string, string> = {};
  const key = getApiKey().trim();
  if (key) headers["X-API-Key"] = key;
  let res: Response;
  try {
    res = await fetch(resolveUrl(path), { headers });
  } catch {
    throw new ApiError(0, "");
  }
  if (!res.ok) throw new ApiError(res.status, "");
  return res.blob();
}

/** POST JSON, read a binary body back (the extracts ZIP download). */
export async function apiPostBlob(path: string, body: unknown): Promise<Blob> {
  const headers: Record<string, string> = { "Content-Type": "application/json" };
  const key = getApiKey().trim();
  if (key) headers["X-API-Key"] = key;
  let res: Response;
  try {
    res = await fetch(resolveUrl(path), {
      method: "POST",
      headers,
      body: JSON.stringify(body),
    });
  } catch {
    throw new ApiError(0, "");
  }
  if (!res.ok) {
    let detail = "";
    try {
      const parsed: unknown = await res.json();
      if (parsed && typeof parsed === "object" && "detail" in parsed) {
        const d = (parsed as { detail: unknown }).detail;
        if (typeof d === "string") detail = d;
      }
    } catch {
      // non-JSON error body
    }
    throw new ApiError(res.status, detail);
  }
  return res.blob();
}

export interface TimelineEntry {
  stage: string;
  started_at: string;
  finished_at: string | null;
}

export interface JobProgress {
  stage: string;
  fraction: number | null;
  done: number;
  total: number;
  timeline?: TimelineEntry[];
}

export interface QueueJob {
  id: number;
  batch_id: string;
  upload_id: string;
  filename: string;
  media_kind: string;
  /** Masked recipient, e.g. "…6543" — the server never sends the full number here. */
  to: string;
  status: string;
  attempts: number;
  error: string | null;
  unconfirmed: boolean;
  sent_as: string | null;
  message_id: string | null;
  note: string | null;
  timings: Record<string, number> | null;
  created_at: string | null;
  finished_at: string | null;
  position?: number;
  worker?: number;
  timeline?: TimelineEntry[];
  progress?: JobProgress;
  duplicate?: boolean;
}

export interface QueuePayload {
  counts: Record<string, number>;
  paused: boolean;
  user_paused: boolean;
  workers: number;
  parallel_same_number: boolean;
  whatsapp: string;
  jobs: QueueJob[];
}

export function fetchQueue(params: {
  limit: number;
  status?: string;
  batchId?: string;
}): Promise<QueuePayload> {
  const p = new URLSearchParams({ limit: String(params.limit) });
  if (params.status) p.set("status", params.status);
  if (params.batchId) p.set("batch_id", params.batchId);
  return apiGet<QueuePayload>(`whatsapp/queue?${p}`);
}

export function cancelJob(jobId: number): Promise<QueueJob> {
  return apiPost<QueueJob>(`whatsapp/jobs/${jobId}/cancel`);
}

export function retryJob(jobId: number): Promise<QueueJob> {
  return apiPost<QueueJob>(`whatsapp/jobs/${jobId}/retry`);
}

export function pauseQueue(paused: boolean): Promise<{ paused: boolean; workers: number }> {
  return apiPost("whatsapp/queue/pause", { paused });
}

/** Re-queue every FAILED job. Unconfirmed jobs are never bulk-retried. */
export function retryFailedJobs(): Promise<{ retried: number }> {
  return apiPost("whatsapp/queue/retry-failed");
}

export function cancelWaitingJobs(batchId?: string): Promise<{ cancelled: number }> {
  return apiPost("whatsapp/queue/cancel", batchId ? { batch_id: batchId } : {});
}

export interface LogLine {
  ts: string;
  level: string;
  logger: string;
  message: string;
}

export function fetchLogs(params: {
  limit: number;
  logger?: string;
  level?: string;
}): Promise<{ logs: LogLine[]; total: number }> {
  const p = new URLSearchParams({ limit: String(params.limit) });
  if (params.logger) p.set("logger", params.logger);
  if (params.level) p.set("level", params.level);
  return apiGet(`logs?${p}`);
}

export interface Contact {
  phone: string;
  name: string | null;
}

export function fetchContacts(): Promise<{ contacts: Contact[] }> {
  return apiGet("whatsapp/contacts");
}

export function saveContact(phone: string, name: string | null): Promise<Contact> {
  return apiPost<Contact>("whatsapp/contacts", { phone, name });
}

export function deleteContact(phone: string): Promise<{ deleted: boolean; phone: string }> {
  return apiDelete(`whatsapp/contacts/${encodeURIComponent(phone)}`);
}

export interface SendResult {
  batch_id: string;
  queued: number;
  duplicates: number;
  whatsapp: string;
  jobs: QueueJob[];
}

export function sendWhatsAppBatch(body: {
  to: string[];
  video_ids: string[];
  caption: string | null;
  as_document: boolean | null;
}): Promise<SendResult> {
  return apiPost<SendResult>("whatsapp/send", body);
}

export function sendWhatsAppImages(body: {
  to: string[];
  thumbnail_ids: string[];
  caption: string | null;
}): Promise<SendResult> {
  return apiPost<SendResult>("whatsapp/send-images", body);
}

export interface ExtractRecord {
  id: string;
  upload_id: string;
  filename: string;
  timestamp: number;
  format: string;
  width: number | null;
  height: number | null;
  size_bytes: number | null;
  primary: boolean;
  created_at: number | null;
  url: string;
}

export function fetchExtracts(): Promise<{ thumbnails: ExtractRecord[] }> {
  return apiGet("extracts");
}

export function extractFrames(
  uploadId: string,
  body: {
    timestamps: number[];
    format: string;
    quality: number;
    width: number | null;
  },
): Promise<{ upload_id: string; thumbnails: ExtractRecord[] }> {
  return apiPost(`videos/${uploadId}/extract`, body);
}

export function deleteExtract(thumbId: string): Promise<{ deleted: boolean; id: string }> {
  return apiDelete(`extracts/${thumbId}`);
}

export function setPrimaryThumbnail(
  uploadId: string,
  thumbnailId: string,
): Promise<{ upload_id: string; thumbnail_id: string; thumbnail_url: string }> {
  return apiPost(`videos/${uploadId}/primary-thumbnail`, { thumbnail_id: thumbnailId });
}

export function downloadExtractsZip(thumbnailIds: string[]): Promise<Blob> {
  return apiPostBlob("extracts/zip", { thumbnail_ids: thumbnailIds });
}

/**
 * The queue SSE stream (GET whatsapp/queue/stream): `queue` events carry
 * the same payload as fetchQueue, `log` events carry new log lines, and
 * `: ping` heartbeats keep it open. Authenticated with the X-API-Key
 * header — never a query parameter. Resolves when the stream ends or the
 * signal aborts; rejects with ApiError on a non-2xx response or a network
 * failure, so the caller can fall back to polling and retry.
 */
export async function streamQueue(
  handlers: {
    onQueue?: (payload: QueuePayload) => void;
    onLog?: (lines: LogLine[]) => void;
  },
  signal: AbortSignal,
): Promise<void> {
  const headers: Record<string, string> = {};
  const key = getApiKey().trim();
  if (key) headers["X-API-Key"] = key;
  let res: Response;
  try {
    res = await fetch(resolveUrl("whatsapp/queue/stream"), { headers, signal });
  } catch (e) {
    if (signal.aborted) return;
    throw new ApiError(0, "");
  }
  if (!res.ok || !res.body) throw new ApiError(res.status, "");
  const reader = res.body.getReader();
  const dec = new TextDecoder();
  let buf = "";
  try {
    for (;;) {
      const { done, value } = await reader.read();
      if (done) break;
      buf += dec.decode(value, { stream: true });
      let i: number;
      while ((i = buf.indexOf("\n\n")) >= 0) {
        const frame = buf.slice(0, i);
        buf = buf.slice(i + 2);
        let ev = "";
        let data = "";
        for (const line of frame.split("\n")) {
          if (line.startsWith("event:")) ev = line.slice(6).trim();
          else if (line.startsWith("data:")) data += line.slice(5).trimStart();
        }
        if (!data) continue;
        try {
          const parsed: unknown = JSON.parse(data);
          if (ev === "queue") handlers.onQueue?.(parsed as QueuePayload);
          else if (ev === "log") {
            const lines = (parsed as { logs?: LogLine[] }).logs;
            if (lines) handlers.onLog?.(lines);
          }
        } catch {
          // bad frame: skip it, keep the stream
        }
      }
    }
  } catch (e) {
    if (signal.aborted) return;
    throw e instanceof ApiError ? e : new ApiError(0, "");
  }
}
