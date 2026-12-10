import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  API_BASE,
  ApiError,
  apiBlob,
  apiDelete,
  apiGet,
  apiPatch,
  apiPost,
  cancelWaitingJobs,
  connectWhatsApp,
  deleteContact,
  deleteVideo,
  downloadExtractsZip,
  extractFrames,
  fetchHealth,
  fetchLogs,
  fetchQueue,
  fetchUploads,
  fetchVideoLink,
  fetchWhatsAppQr,
  fetchWhatsAppStatus,
  getApiKey,
  logoutWhatsApp,
  pauseQueue,
  renameVideo,
  retryFailedJobs,
  saveContact,
  sendWhatsAppBatch,
  setApiKey,
  setPrimaryThumbnail,
  streamQueue,
} from "./client";

type FetchMock = ReturnType<typeof vi.fn>;

function jsonResponse(status: number, body: unknown): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

let fetchMock: FetchMock;

beforeEach(() => {
  sessionStorage.clear();
  fetchMock = vi.fn();
  vi.stubGlobal("fetch", fetchMock);
});

afterEach(() => {
  vi.unstubAllGlobals();
});

function lastCall(): [string, RequestInit] {
  const call = fetchMock.mock.calls[fetchMock.mock.calls.length - 1] as [
    string,
    RequestInit,
  ];
  return call;
}

describe("api client", () => {
  it("GET joins the base path and sends X-API-Key when vu-key is set", async () => {
    sessionStorage.setItem("vu-key", "secret-key");
    fetchMock.mockResolvedValue(
      jsonResponse(200, { enabled: true, state: "connected", connected: true }),
    );

    const status = await fetchWhatsAppStatus();

    expect(status.connected).toBe(true);
    const [url, init] = lastCall();
    expect(url).toBe(`${API_BASE}/whatsapp/status`);
    expect(init.method).toBe("GET");
    expect(init.headers).toMatchObject({ "X-API-Key": "secret-key" });
  });

  it("sends no key header when no key is saved", async () => {
    fetchMock.mockResolvedValue(jsonResponse(200, { status: "ok", auth_required: false }));

    const health = await fetchHealth();

    expect(health.auth_required).toBe(false);
    const [url, init] = lastCall();
    expect(url).toBe(`${API_BASE}/health`);
    expect(init.headers).not.toHaveProperty("X-API-Key");
  });

  it("does not double-prefix a server-absolute path", async () => {
    fetchMock.mockResolvedValue(jsonResponse(200, {}));

    await apiGet(`${API_BASE}/videos/abc/thumbnail`);

    expect(lastCall()[0]).toBe(`${API_BASE}/videos/abc/thumbnail`);
  });

  it("throws ApiError with status and detail from a JSON error body", async () => {
    fetchMock.mockResolvedValue(jsonResponse(401, { detail: "bad key" }));

    const err = await apiGet("whatsapp/status").catch((e: unknown) => e);

    expect(err).toBeInstanceOf(ApiError);
    expect((err as ApiError).status).toBe(401);
    expect((err as ApiError).detail).toBe("bad key");
  });

  it("throws ApiError with empty detail for a non-JSON error body", async () => {
    fetchMock.mockResolvedValue(
      new Response("<html>proxy error</html>", {
        status: 502,
        headers: { "Content-Type": "text/html" },
      }),
    );

    const err = await apiGet("health").catch((e: unknown) => e);

    expect(err).toBeInstanceOf(ApiError);
    expect((err as ApiError).status).toBe(502);
    expect((err as ApiError).detail).toBe("");
  });

  it("throws ApiError status 0 on network failure", async () => {
    fetchMock.mockRejectedValue(new TypeError("fetch failed"));

    const err = await apiGet("health").catch((e: unknown) => e);

    expect(err).toBeInstanceOf(ApiError);
    expect((err as ApiError).status).toBe(0);
    expect((err as ApiError).detail).toBe("");
  });

  it("POST sends a JSON body with content-type", async () => {
    fetchMock.mockResolvedValue(jsonResponse(200, { ok: true }));

    await apiPost("whatsapp/send-text", { to: "+966500000000", text: "hi" });

    const [url, init] = lastCall();
    expect(url).toBe(`${API_BASE}/whatsapp/send-text`);
    expect(init.method).toBe("POST");
    expect(init.headers).toMatchObject({ "Content-Type": "application/json" });
    expect(init.body).toBe(JSON.stringify({ to: "+966500000000", text: "hi" }));
  });

  it("PATCH and DELETE use their methods", async () => {
    fetchMock.mockResolvedValue(jsonResponse(200, {}));
    await apiPatch("videos/abc", { title: "new" });
    expect(lastCall()[1].method).toBe("PATCH");
    expect(lastCall()[0]).toBe(`${API_BASE}/videos/abc`);

    fetchMock.mockResolvedValue(new Response(null, { status: 204 }));
    await expect(apiDelete("videos/abc")).resolves.toBeUndefined();
    expect(lastCall()[1].method).toBe("DELETE");
  });

  it("passes Arabic text and Arabic-Indic digits through unmangled", async () => {
    fetchMock.mockResolvedValue(jsonResponse(200, { ok: true }));
    const arabicName = "فيديو-١٢٣.mp4";

    await apiPost(`videos/${arabicName}/rename`, { title: "عنوان ٤٥٦" });

    const [url, init] = lastCall();
    expect(url).toBe(`${API_BASE}/videos/${arabicName}/rename`);
    expect(init.body).toBe(JSON.stringify({ title: "عنوان ٤٥٦" }));
  });

  it("setApiKey trims, stores, and removes on empty", () => {
    setApiKey("  abc  ");
    expect(getApiKey()).toBe("abc");
    expect(sessionStorage.getItem("vu-key")).toBe("abc");

    setApiKey("   ");
    expect(getApiKey()).toBe("");
    expect(sessionStorage.getItem("vu-key")).toBeNull();
  });
});

import {
  apiFetch,
  chunkEnd,
  patchUploadChunk,
  tiktokThumbnailUrl,
} from "./client";

describe("upload-page client extensions", () => {
  it("builds the TikTok thumbnail proxy URL same-origin, encoded", () => {
    expect(tiktokThumbnailUrl("https://p16.tiktokcdn-us.com/a b.jpg?x=1&y=2")).toBe(
      `${API_BASE}/tiktok/thumbnail?url=${encodeURIComponent(
        "https://p16.tiktokcdn-us.com/a b.jpg?x=1&y=2",
      )}`,
    );
  });

  it("chunkEnd honours the 1 MiB floor and clamps to the file size", () => {
    expect(chunkEnd(0, 100 * 1024 * 1024, 16 * 1024 * 1024)).toBe(16 * 1024 * 1024);
    expect(chunkEnd(0, 100 * 1024 * 1024, 0)).toBe(16 * 1024 * 1024);
    expect(chunkEnd(0, 100 * 1024 * 1024, 512)).toBe(1024 * 1024);
    expect(chunkEnd(99 * 1024 * 1024, 100 * 1024 * 1024, 16 * 1024 * 1024)).toBe(
      100 * 1024 * 1024,
    );
  });

  it("apiFetch resolves the URL and adds no key header of its own", async () => {
    sessionStorage.setItem("vu-key", "secret-key");
    fetchMock.mockResolvedValue(jsonResponse(200, { offset: 5 }));
    const res = await apiFetch("uploads/abc", {
      headers: { "X-Upload-Token": "tok" },
    });
    expect(res.status).toBe(200);
    const [url, init] = lastCall();
    expect(url).toBe(`${API_BASE}/uploads/abc`);
    expect(init.headers).toEqual({ "X-Upload-Token": "tok" });
  });

  it("patchUploadChunk sends token/offset headers and the binary body", async () => {
    const sent: { headers: Record<string, string>; body: unknown; method: string; url: string } =
      { headers: {}, body: null, method: "", url: "" };
    class FakeXhr {
      upload: { onprogress: ((e: unknown) => void) | null } = { onprogress: null };
      onload: (() => void) | null = null;
      onerror: (() => void) | null = null;
      onabort: (() => void) | null = null;
      status = 200;
      responseText = JSON.stringify({ offset: 1234 });
      open(method: string, url: string) {
        sent.method = method;
        sent.url = url;
      }
      setRequestHeader(k: string, v: string) {
        sent.headers[k] = v;
      }
      send(body: unknown) {
        sent.body = body;
        this.upload.onprogress?.({ lengthComputable: true, loaded: 10 });
        this.onload?.();
      }
    }
    vi.stubGlobal("XMLHttpRequest", FakeXhr);
    const progress: number[] = [];
    const blob = new Blob(["hello"]);
    const res = await patchUploadChunk({
      uploadId: "abc123",
      token: "tok",
      offset: 100,
      blob,
      onProgress: (n) => progress.push(n),
    });
    expect(sent.method).toBe("PATCH");
    expect(sent.url).toBe(`${API_BASE}/uploads/abc123`);
    expect(sent.headers).toEqual({
      "X-Upload-Token": "tok",
      "Upload-Offset": "100",
      "Content-Type": "application/offset+octet-stream",
    });
    expect(sent.body).toBe(blob);
    expect(progress).toEqual([10]);
    expect(res).toEqual({ status: 200, body: { offset: 1234 } });
  });
});

describe("dashboard helpers (phase d)", () => {
  beforeEach(() => {
    sessionStorage.setItem("vu-key", "secret-key");
    fetchMock.mockResolvedValue(jsonResponse(200, {}));
  });

  it("fetchUploads builds the query with search and filters", async () => {
    await fetchUploads({
      limit: 24,
      skip: 48,
      sort: "size",
      order: "asc",
      status: "complete",
      q: "فيلا الرياض",
    });
    const [url, init] = lastCall();
    const parsed = new URL(url, "http://x");
    expect(parsed.pathname).toBe(`${API_BASE}/uploads`);
    expect(parsed.searchParams.get("limit")).toBe("24");
    expect(parsed.searchParams.get("skip")).toBe("48");
    expect(parsed.searchParams.get("sort")).toBe("size");
    expect(parsed.searchParams.get("order")).toBe("asc");
    expect(parsed.searchParams.get("status")).toBe("complete");
    expect(parsed.searchParams.get("q")).toBe("فيلا الرياض");
    expect(init.headers).toMatchObject({ "X-API-Key": "secret-key" });
    expect(url).not.toContain("secret-key");
  });

  it("fetchUploads omits empty status/q", async () => {
    await fetchUploads({ limit: 24, skip: 0, sort: "created_at", order: "desc" });
    const [url] = lastCall();
    expect(url).not.toContain("status=");
    expect(url).not.toContain("q=");
  });

  it("rename/delete/link hit the video routes", async () => {
    await renameVideo("a".repeat(32), "New title");
    let [url, init] = lastCall();
    expect(url).toBe(`${API_BASE}/videos/${"a".repeat(32)}`);
    expect(init.method).toBe("PATCH");
    expect(JSON.parse(init.body as string)).toEqual({ title: "New title" });

    fetchMock.mockResolvedValue(new Response(null, { status: 204 }));
    await deleteVideo("b".repeat(32));
    [url, init] = lastCall();
    expect(url).toBe(`${API_BASE}/videos/${"b".repeat(32)}`);
    expect(init.method).toBe("DELETE");

    fetchMock.mockResolvedValue(jsonResponse(200, { url: "/x", expires_in: 300 }));
    await fetchVideoLink("c".repeat(32));
    [url, init] = lastCall();
    expect(url).toBe(`${API_BASE}/videos/${"c".repeat(32)}/link`);
    expect(init.method).toBe("POST");
  });

  it("apiBlob passes server-absolute thumbnail URLs through untouched", async () => {
    fetchMock.mockResolvedValue(
      new Response(new Uint8Array([1, 2, 3, 4]), {
        status: 200,
        headers: { "Content-Type": "image/jpeg" },
      }),
    );
    const blob = await apiBlob(`/api/v1/videos/${"d".repeat(32)}/thumbnail`);
    expect(blob.size).toBe(4);
    const [url, init] = lastCall();
    expect(url).toBe(`/api/v1/videos/${"d".repeat(32)}/thumbnail`);
    expect(init.headers).toMatchObject({ "X-API-Key": "secret-key" });
  });

  it("queue helpers: fetch with filter, pause, retry-failed, cancel-all", async () => {
    await fetchQueue({ limit: 40, status: "failed" });
    let [url] = lastCall();
    expect(url).toBe(`${API_BASE}/whatsapp/queue?limit=40&status=failed`);

    await pauseQueue(true);
    let init: RequestInit;
    [url, init] = lastCall();
    expect(url).toBe(`${API_BASE}/whatsapp/queue/pause`);
    expect(JSON.parse(init.body as string)).toEqual({ paused: true });

    await retryFailedJobs();
    [url] = lastCall();
    expect(url).toBe(`${API_BASE}/whatsapp/queue/retry-failed`);

    await cancelWaitingJobs();
    [url, init] = lastCall();
    expect(url).toBe(`${API_BASE}/whatsapp/queue/cancel`);
    expect(JSON.parse(init.body as string)).toEqual({});

    await cancelWaitingJobs("batch-1");
    [, init] = lastCall();
    expect(JSON.parse(init.body as string)).toEqual({ batch_id: "batch-1" });
  });

  it("fetchLogs passes logger/level filters", async () => {
    await fetchLogs({ limit: 200, logger: "whatsapp", level: "WARNING" });
    const [url] = lastCall();
    expect(url).toBe(`${API_BASE}/logs?limit=200&logger=whatsapp&level=WARNING`);
  });

  it("contacts save/delete encode the phone", async () => {
    await saveContact("+966500000000", "Sultan");
    let [url, init] = lastCall();
    expect(url).toBe(`${API_BASE}/whatsapp/contacts`);
    expect(JSON.parse(init.body as string)).toEqual({
      phone: "+966500000000",
      name: "Sultan",
    });

    await deleteContact("+966500000000");
    [url, init] = lastCall();
    expect(url).toBe(`${API_BASE}/whatsapp/contacts/%2B966500000000`);
    expect(init.method).toBe("DELETE");
  });

  it("dispatcher send posts targets, videos, caption and as_document", async () => {
    await sendWhatsAppBatch({
      to: ["+966500000000"],
      video_ids: ["a".repeat(32)],
      caption: "Hi {name}",
      as_document: null,
    });
    const [url, init] = lastCall();
    expect(url).toBe(`${API_BASE}/whatsapp/send`);
    expect(JSON.parse(init.body as string)).toEqual({
      to: ["+966500000000"],
      video_ids: ["a".repeat(32)],
      caption: "Hi {name}",
      as_document: null,
    });
  });

  it("extracts: extract, primary, zip blob", async () => {
    await extractFrames("e".repeat(32), {
      timestamps: [1.5, 3],
      format: "jpg",
      quality: 90,
      width: null,
    });
    let [url, init] = lastCall();
    expect(url).toBe(`${API_BASE}/videos/${"e".repeat(32)}/extract`);
    expect(JSON.parse(init.body as string)).toEqual({
      timestamps: [1.5, 3],
      format: "jpg",
      quality: 90,
      width: null,
    });

    await setPrimaryThumbnail("e".repeat(32), "thumb-1");
    [url, init] = lastCall();
    expect(url).toBe(`${API_BASE}/videos/${"e".repeat(32)}/primary-thumbnail`);
    expect(JSON.parse(init.body as string)).toEqual({ thumbnail_id: "thumb-1" });

    fetchMock.mockResolvedValue(
      new Response(new Uint8Array([1, 2, 3]), {
        status: 200,
        headers: { "Content-Type": "application/zip" },
      }),
    );
    const blob = await downloadExtractsZip(["t1", "t2"]);
    expect(blob.size).toBe(3);
    [url, init] = lastCall();
    expect(url).toBe(`${API_BASE}/extracts/zip`);
    expect(JSON.parse(init.body as string)).toEqual({ thumbnail_ids: ["t1", "t2"] });
  });

  it("streamQueue authenticates with the header and parses queue/log events", async () => {
    const frames =
      'event: queue\ndata: {"counts":{},"jobs":[]}\n\n' +
      ": ping\n\n" +
      'event: log\ndata: {"logs":[{"ts":"t","level":"INFO","logger":"video_upload.whatsapp","message":"hi"}]}\n\n';
    fetchMock.mockResolvedValue(
      new Response(frames, {
        status: 200,
        headers: { "Content-Type": "text/event-stream" },
      }),
    );
    const queues: unknown[] = [];
    const logs: unknown[] = [];
    await streamQueue(
      {
        onQueue: (p) => queues.push(p),
        onLog: (lines) => logs.push(...lines),
      },
      new AbortController().signal,
    );
    const [url, init] = lastCall();
    expect(url).toBe(`${API_BASE}/whatsapp/queue/stream`);
    expect(url).not.toContain("secret-key");
    expect(init.headers).toMatchObject({ "X-API-Key": "secret-key" });
    expect(queues).toEqual([{ counts: {}, jobs: [] }]);
    expect(logs).toEqual([
      { ts: "t", level: "INFO", logger: "video_upload.whatsapp", message: "hi" },
    ]);
  });

  it("streamQueue rejects on a non-2xx response so callers can poll", async () => {
    fetchMock.mockResolvedValue(jsonResponse(401, { detail: "bad key" }));
    await expect(
      streamQueue({}, new AbortController().signal),
    ).rejects.toMatchObject({ status: 401 });
  });
});

describe("whatsapp connect helpers (phase e)", () => {
  it("fetchWhatsAppQr sends the key header, never in the URL, and returns the PNG blob", async () => {
    sessionStorage.setItem("vu-key", "secret-key");
    fetchMock.mockResolvedValue(
      new Response(new Uint8Array([137, 80, 78, 71]), {
        status: 200,
        headers: { "Content-Type": "image/png" },
      }),
    );

    const blob = await fetchWhatsAppQr();

    expect(blob.size).toBe(4);
    expect(blob.type).toBe("image/png");
    const [url, init] = lastCall();
    expect(url).toBe(`${API_BASE}/whatsapp/qr`);
    expect(url).not.toContain("secret-key");
    expect(init.headers).toMatchObject({ "X-API-Key": "secret-key" });
  });

  it("fetchWhatsAppQr surfaces 404 (no code waiting) as ApiError status", async () => {
    fetchMock.mockResolvedValue(jsonResponse(404, { detail: "No QR code right now" }));
    await expect(fetchWhatsAppQr()).rejects.toMatchObject({ status: 404 });
  });

  it("connectWhatsApp and logoutWhatsApp POST with the key header", async () => {
    sessionStorage.setItem("vu-key", "secret-key");
    fetchMock.mockResolvedValue(jsonResponse(202, { status: "connecting" }));
    await expect(connectWhatsApp()).resolves.toEqual({ status: "connecting" });
    let [url, init] = lastCall();
    expect(url).toBe(`${API_BASE}/whatsapp/connect`);
    expect(init.method).toBe("POST");
    expect(init.headers).toMatchObject({ "X-API-Key": "secret-key" });
    expect(url).not.toContain("secret-key");

    fetchMock.mockResolvedValue(jsonResponse(200, { state: "logged_out" }));
    await expect(logoutWhatsApp()).resolves.toEqual({ state: "logged_out" });
    [url, init] = lastCall();
    expect(url).toBe(`${API_BASE}/whatsapp/logout`);
    expect(init.method).toBe("POST");
    expect(init.headers).toMatchObject({ "X-API-Key": "secret-key" });
  });
});
