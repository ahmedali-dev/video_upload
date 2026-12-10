import { Link } from "react-router-dom";
import { useCallback, useEffect, useRef, useState } from "react";
import type { ReactNode } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  ApiError,
  apiFetch,
  apiPost,
  cancelTikTokBatch,
  chunkEnd,
  fetchLinkJobs,
  fetchTikTokBatch,
  fetchTikTokProfile,
  getApiKey,
  patchUploadChunk,
  startLinkDownload,
  startTikTokDownload,
  tiktokThumbnailUrl,
} from "../api/client";
import type {
  TikTokBatch,
  TikTokVideo,
  UploadComplete,
  UploadSession,
  UploadStatus,
} from "../api/client";
import { authRequiredFrom, useHealth } from "../api/hooks";
import {
  ChevronDownIcon,
  CloseIcon,
  DownloadIcon,
  EyeIcon,
  GlobeIcon,
  PlayIcon,
  RetryIcon,
  TrashIcon,
} from "../components/icons";
import { useI18n } from "../i18n/I18nContext";
import type { StringKey, Translate } from "../i18n/strings";
import { Sha256, hashBlob } from "./upload/hash";
import HashWorker from "./upload/hash.worker?worker";
import { DEFAULT_TEMPLATE, ttFmtDate, ttRenderName } from "./upload/naming";
import "./upload/upload.css";

// Phase (c) port of the legacy upload page (frontend/src/pages/upload/
// main.jsx): same three tabs (chunked upload / download from a link /
// TikTok profile), same states, errors, polling and strings. The upload
// engine keeps the legacy discipline — items are mutable objects in a ref
// and every mutation goes through schedule()/renderAll() bumping a tick —
// while link-job and TikTok-batch polling go through TanStack Query.
// Differences from legacy, all shell-level: the API key row, WhatsApp pill
// and sidebar live in the SPA Shell; the file filter is a page input
// instead of the legacy top-bar search. No Delivery rail (v38 rule).

class Cancelled extends Error {}

const iso = (s: string) => "\u2068" + s + "\u2069";
function fmtTime(sec: number): string {
  sec = Math.max(0, Math.round(sec));
  const h = Math.floor(sec / 3600);
  const m = Math.floor((sec % 3600) / 60);
  const s = sec % 60;
  return h
    ? `${h}:${String(m).padStart(2, "0")}:${String(s).padStart(2, "0")}`
    : `${m}:${String(s).padStart(2, "0")}`;
}

function storeGet(area: "localStorage" | "sessionStorage", k: string): string | null {
  try {
    return window[area].getItem(k);
  } catch {
    return null;
  }
}
function storeSet(area: "localStorage" | "sessionStorage", k: string, v: string): void {
  try {
    window[area].setItem(k, v);
  } catch {
    /* ignore */
  }
}
function storeDel(area: "localStorage" | "sessionStorage", k: string): void {
  try {
    window[area].removeItem(k);
  } catch {
    /* ignore */
  }
}

async function readJson<T>(res: Response): Promise<T | null> {
  try {
    return (await res.json()) as T;
  } catch {
    return null;
  }
}

type ItemState = "queued" | "active" | "done" | "error" | "cancelled";
interface Item {
  id: number;
  file: File;
  state: ItemState;
  stage: string;
  sent: number;
  hashDone: number;
  retryIn: number;
  resumedPct: number;
  err: unknown;
  duration: number;
  thumbUrl: string | null;
  result: UploadComplete | null;
  session: UploadSession | null;
  sessionKey: string | null;
  cancelled: boolean;
  cancelHash: (() => void) | null;
  xhr: XMLHttpRequest | null;
}

function IconBtn(props: {
  icon: ReactNode;
  label: string;
  className?: string;
  id?: string;
  disabled?: boolean;
  hidden?: boolean;
  onClick?: () => void;
}) {
  return (
    <button
      type="button"
      id={props.id}
      className={props.className}
      title={props.label}
      aria-label={props.label}
      disabled={props.disabled}
      hidden={props.hidden}
      onClick={props.onClick}
    >
      {props.icon}
    </button>
  );
}

const PARALLEL_OPTIONS = ["1", "2", "3", "4", "6", "8", "10", "12"];

/* Custom dropdown: the native <select> stays in the DOM as the state
   holder; the button + menu are the UI. Ported from the legacy page. */
function Dropdown(props: {
  id: string;
  value: string;
  options: { value: string; label: string }[];
  onChange: (v: string) => void;
  open: boolean;
  onOpen: () => void;
  onClose: () => void;
  openBtnRef: { current: HTMLButtonElement | null };
}) {
  const { id, value, options, onChange, open, onOpen, onClose, openBtnRef } = props;
  const btnRef = useRef<HTMLButtonElement>(null);
  const menuRef = useRef<HTMLDivElement>(null);
  const [activeIdx, setActiveIdx] = useState(0);
  const selected = options.find((o) => o.value === value);
  useEffect(() => {
    if (!open) return;
    setActiveIdx(Math.max(0, options.findIndex((o) => o.value === value)));
    const menu = menuRef.current;
    if (menu) menu.classList.toggle("up", menu.getBoundingClientRect().bottom > window.innerHeight - 8);
    // Captured at open time, like the legacy page.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open ]);
  useEffect(() => {
    if (open && menuRef.current?.children[activeIdx]) {
      menuRef.current.children[activeIdx]?.scrollIntoView({ block: "nearest" });
    }
  }, [activeIdx, open]);
  const choose = (o: { value: string }) => {
    onChange(o.value);
    onClose();
    btnRef.current?.focus();
  };
  return (
    <span
      className="dd"
      onKeyDown={(e) => {
        if (!open) return;
        if (e.key === "Escape") {
          e.preventDefault();
          onClose();
          btnRef.current?.focus();
        } else if (e.key === "ArrowDown" || e.key === "ArrowUp") {
          e.preventDefault();
          setActiveIdx((i) => (i + (e.key === "ArrowDown" ? 1 : -1) + options.length) % options.length);
        } else if (e.key === "Enter" || e.key === " ") {
          e.preventDefault();
          const o = options[activeIdx];
          if (o) choose(o);
        }
      }}
    >
      <select id={id} value={value} onChange={(e) => onChange(e.target.value)}>
        {options.map((o) => (
          <option key={o.value} value={o.value}>
            {o.label}
          </option>
        ))}
      </select>
      <button
        ref={btnRef}
        type="button"
        className="dd-btn"
        aria-haspopup="listbox"
        aria-expanded={open ? "true" : "false"}
        onClick={() => {
          if (open) onClose();
          else {
            openBtnRef.current = btnRef.current;
            onOpen();
          }
        }}
        onKeyDown={(e) => {
          if (e.key === "ArrowDown" || e.key === "ArrowUp" || e.key === "Enter" || e.key === " ") {
            if (open) return;
            e.preventDefault();
            e.stopPropagation();
            openBtnRef.current = btnRef.current;
            onOpen();
          }
        }}
      >
        <span className="dd-label">{selected ? selected.label : ""}</span>
        <ChevronDownIcon />
      </button>
      {open ? (
        <div ref={menuRef} className="dd-menu" role="listbox">
          {options.map((o, i) => (
            <button
              key={o.value}
              type="button"
              className={"dd-opt" + (i === activeIdx ? " active" : "")}
              role="option"
              aria-selected={o.value === value}
              onClick={() => choose(o)}
            >
              <span className="tick">✓</span>
              <span className="dd-label">{o.label}</span>
            </button>
          ))}
        </div>
      ) : null}
    </span>
  );
}

function FileRow(props: {
  it: Item;
  t: Translate;
  fmtBytes: (n: number) => string;
  statusText: (it: Item) => string;
  schedule: (it?: Item) => void;
  onAction: (it: Item) => void;
}) {
  const { it, t, fmtBytes, statusText, schedule, onAction } = props;
  const active = it.state === "active" || it.state === "queued";
  return (
    <li data-state={it.state}>
      <div className="fthumb">
        {it.thumbUrl ? (
          <>
            <video
              ref={(el) => {
                if (el) el.muted = true;
              }}
              muted
              playsInline
              preload="metadata"
              src={it.thumbUrl}
              onLoadedMetadata={(e) => {
                it.duration = e.currentTarget.duration;
                schedule(it);
              }}
            />
            {it.duration ? <span className="fdur">{fmtTime(it.duration)}</span> : null}
          </>
        ) : (
          <span className="fno">▶</span>
        )}
      </div>
      <div className="fbody">
        <div className="top">
          <span className="fname" dir="auto" title={it.file.name}>
            {it.file.name}
          </span>
          <span className="fsize">
            {fmtBytes(it.file.size) + (it.duration ? " · " + fmtTime(it.duration) : "")}
          </span>
        </div>
        <div className="bot">
          <span className="spin" hidden={it.state !== "active"}></span>
          <span className="st">{statusText(it)}</span>
          <IconBtn
            className="rm icon"
            icon={active ? <CloseIcon /> : <TrashIcon />}
            label={active ? t("cancelOne") : t("remove")}
            onClick={() => onAction(it)}
          />
        </div>
      </div>
    </li>
  );
}

function TikTokCard(props: {
  v: TikTokVideo;
  t: Translate;
  selected: boolean;
  onToggle: () => void;
}) {
  const { v, t, selected, onToggle } = props;
  const [thumbBroken, setThumbBroken] = useState(false);
  const meta = [
    ttFmtDate(v.upload_date),
    v.duration != null ? fmtTime(v.duration) : "",
    v.view_count != null ? t("ttViews", { n: String(v.view_count) }) : "",
  ]
    .filter(Boolean)
    .join(" · ");
  return (
    <li className={"ttcard" + (selected ? " picked" : "")}>
      <label className="ttthumb">
        <input
          type="checkbox"
          checked={selected}
          onChange={onToggle}
          aria-label={v.title || t("ttUntitled")}
        />
        {v.thumbnail && !thumbBroken ? (
          // Thumbnails load through the server-side proxy, never hotlinked:
          // TikTok's image CDN hosts are a different domain from
          // *.tiktokcdn.com, so the CSP can never cover them reliably —
          // same-origin /api/v1/tiktok/thumbnail is.
          <img
            src={tiktokThumbnailUrl(v.thumbnail)}
            alt=""
            loading="lazy"
            onError={() => setThumbBroken(true)}
          />
        ) : (
          <span className="ttno">▶</span>
        )}
        {v.duration != null ? <span className="ttdur">{fmtTime(v.duration)}</span> : null}
      </label>
      <div className="ttmeta">
        <span className="tttitle" dir="auto" title={v.title || t("ttUntitled")}>
          {v.title || t("ttUntitled")}
        </span>
        <span className="ttsub">{meta}</span>
      </div>
    </li>
  );
}

/* Skeleton cards while a profile loads: same card shape (9:16 thumb +
   two text lines), aria-hidden — the "Fetching…" line is the
   screen-reader announcement. */
function TikTokSkeletonCard() {
  return (
    <li className="ttcard ttskel" aria-hidden="true">
      <span className="ttthumb ttskel-thumb" />
      <div className="ttmeta">
        <span className="ttskel-line" />
        <span className="ttskel-line short" />
      </div>
    </li>
  );
}

export default function UploadPage() {
  const { t, fmtBytes } = useI18n();
  const health = useHealth();
  const authRequired = authRequiredFrom(health.data);
  const queryClient = useQueryClient();

  // Stable translate/format reading the latest language from refs, so the
  // async engine closures always speak the language on screen (legacy t).
  const tRef = useRef(t);
  tRef.current = t;
  const fmtRef = useRef(fmtBytes);
  fmtRef.current = fmtBytes;
  const tt = useCallback<Translate>((key, vars) => tRef.current(key, vars), []);

  const st = useRef({
    items: [] as Item[],
    running: false,
    tab: "link" as "link" | "tiktok",
    linkUrl: "",
    linkMsg: "",
    linkMsgErr: false,
    linkBusy: false,
    ttUsername: "",
    ttMsg: "",
    ttMsgErr: false,
    ttVideos: [] as TikTokVideo[],
    ttDisplayName: "",
    ttTotal: 0,
    ttHasMore: false,
    ttSkipped: 0,
    ttLoadedUsername: "",
    ttSelected: new Set<string>(),
    ttTemplate: DEFAULT_TEMPLATE,
    ttBatchBusy: false,
    dropOver: false,
  });
  const [, setTick] = useState(0);
  const frameRef = useRef(0);
  const schedule = useCallback((_it?: Item) => {
    if (frameRef.current) return;
    frameRef.current = (window.requestAnimationFrame || setTimeout)(() => {
      frameRef.current = 0;
      setTick((x) => x + 1);
    });
  }, []);
  const renderAll = useCallback(() => setTick((x) => x + 1), []);

  const [msg, setMsgState] = useState<{ fn: () => string; kind: string }>({
    fn: () => "",
    kind: "",
  });
  const setMsg = useCallback((textOrFn: string | (() => string), kind = "") => {
    setMsgState({
      fn: typeof textOrFn === "function" ? textOrFn : () => textOrFn,
      kind,
    });
  }, []);

  const [parallel, setParallel] = useState<string>(() => {
    const p = storeGet("localStorage", "vu-par");
    return p && PARALLEL_OPTIONS.includes(p) ? p : "3";
  });
  const parallelRef = useRef(parallel);
  parallelRef.current = parallel;
  const [filterQ, setFilterQ] = useState("");
  const [openDd, setOpenDd] = useState<string | null>(null);
  const openDdRef = useRef<string | null>(null);
  openDdRef.current = openDd;
  const openDdBtnRef = useRef<HTMLButtonElement | null>(null);
  const fileRef = useRef<HTMLInputElement>(null);
  const nextIdRef = useRef(1);
  const refreshTimerRef = useRef<ReturnType<typeof setInterval> | null>(null);

  /* ------------------------------------------------------------ hashing */
  const workerRef = useRef<Worker | null>(null);
  const workerWasmRef = useRef<boolean | null>(null);
  const hashJobsRef = useRef(
    new Map<number, { resolve: (h: string) => void; reject: (e: Error) => void; onProgress: (done: number) => void }>(),
  );
  useEffect(() => {
    let worker: Worker | null = null;
    try {
      worker = new HashWorker();
      worker.onmessage = (e: MessageEvent) => {
        const m = e.data as { type: string; id?: number; done?: number; hex?: string; wasm?: boolean };
        if (m.type === "ready") {
          workerWasmRef.current = !!m.wasm;
          return;
        }
        const job = m.id != null ? hashJobsRef.current.get(m.id) : undefined;
        if (!job || m.id == null) return;
        if (m.type === "progress") job.onProgress(m.done ?? 0);
        else {
          hashJobsRef.current.delete(m.id);
          if (m.type === "done") job.resolve(m.hex ?? "");
          else job.reject(new Error("hash"));
        }
      };
      worker.onerror = () => {
        hashJobsRef.current.forEach((j) => j.reject(new Error("worker")));
        hashJobsRef.current.clear();
        workerRef.current = null;
      };
      workerRef.current = worker;
    } catch {
      workerRef.current = null;
    }
    // Exposed so the checksum path can be verified from a browser (legacy
    // window.__vu did the same).
    (window as unknown as { __vu: unknown }).__vu = {
      usingWorker: () => !!workerRef.current,
      wasm: () => workerWasmRef.current,
    };
    return () => {
      worker?.terminate();
      if (workerRef.current === worker) workerRef.current = null;
    };
  }, []);

  const hashItem = useCallback(
    async (item: Item): Promise<string> => {
      const worker = workerRef.current;
      if (worker) {
        try {
          return await new Promise<string>((resolve, reject) => {
            hashJobsRef.current.set(item.id, {
              resolve,
              reject,
              onProgress: (done) => {
                item.hashDone = done;
                schedule(item);
              },
            });
            item.cancelHash = () => worker.postMessage({ type: "cancel", id: item.id });
            worker.postMessage({ type: "hash", id: item.id, file: item.file });
          });
        } catch (e) {
          if (item.cancelled) throw e;
          /* worker unusable: hash here instead (JS fallback, as legacy) */
        }
      }
      item.cancelHash = () => {};
      return hashBlob(
        item.file,
        () => new Sha256(),
        (done) => {
          item.hashDone = done;
          schedule(item);
        },
        () => item.cancelled,
      );
    },
    [schedule],
  );

  /* ------------------------------------------------------------- errors */
  const failFrom = useCallback((status: number, body: unknown): ApiError => {
    const d = (body as { detail?: unknown } | null)?.detail;
    const detail =
      typeof d === "string"
        ? d
        : d && typeof d === "object" && "message" in d
          ? String((d as { message: unknown }).message ?? "")
          : "";
    return new ApiError(status, detail);
  }, []);
  const errorText = useCallback(
    (e: unknown): string => {
      if (e instanceof ApiError) {
        const m = ({ 401: "e401", 413: "e413", 415: "e415", 507: "e507" } as Record<number, StringKey>)[e.status];
        if (m) return tt(m);
        if (e.status === 422) return tt("e422", { detail: e.detail });
        if (e.status === 0) return tt("eNet");
        return tt("eGen", { status: String(e.status) });
      }
      return tt("eNet");
    },
    [tt],
  );
  const statusText = useCallback(
    (it: Item): string => {
      switch (it.state) {
        case "queued":
          return tt("st_queued");
        case "active":
          if (it.stage === "uploading") {
            if (it.retryIn) return tt("retryIn", { s: String(it.retryIn) });
            return tt("st_uploading") + (it.resumedPct ? " · " + tt("resumed", { pct: String(it.resumedPct) }) : "");
          }
          return tt(
            ({ checking: "st_checking", hashing: "st_hashing", verifying: "st_verifying" } as Record<string, StringKey>)[it.stage] ??
              "st_checking",
          );
        case "done":
          return tt("st_done") + " · " + tt("saved", { name: iso(it.result?.stored_as ?? "") });
        case "error":
          return errorText(it.err);
        default:
          return tt("st_cancelled");
      }
    },
    [tt, errorText],
  );

  /* ------------------------------------------------- download from a link */
  const linkEnabled = health.data !== undefined && (!authRequired || getApiKey().trim() !== "");
  const linkJobsQuery = useQuery({
    queryKey: ["link-jobs"],
    queryFn: fetchLinkJobs,
    enabled: linkEnabled,
    refetchInterval: (query) =>
      query.state.data?.jobs.some((j) => j.status !== "ready" && j.status !== "failed")
        ? 2000
        : false,
  });
  const linkJobs = linkJobsQuery.data?.jobs ?? [];
  useEffect(() => {
    if (linkJobsQuery.data && linkJobsQuery.data.ytdlp_available === false) {
      st.current.linkMsg = tt("linkNoYtdlp");
      st.current.linkMsgErr = true;
      renderAll();
    }
  }, [linkJobsQuery.data, tt, renderAll]);
  useEffect(() => {
    const e = linkJobsQuery.error;
    if (e instanceof ApiError && e.status === 503) {
      st.current.linkMsg = tt("linkNoYtdlp");
      st.current.linkMsgErr = true;
      renderAll();
    }
  }, [linkJobsQuery.error, tt, renderAll]);

  const submitLink = useCallback(async () => {
    const url = st.current.linkUrl.trim();
    if (!url) return;
    st.current.linkMsg = "";
    st.current.linkMsgErr = false;
    if (!/^https?:\/\//i.test(url)) {
      st.current.linkMsg = tt("linkBadUrl");
      st.current.linkMsgErr = true;
      renderAll();
      return;
    }
    st.current.linkBusy = true;
    renderAll();
    try {
      await startLinkDownload(url);
      st.current.linkUrl = "";
      st.current.linkMsg = tt("linkStarted");
      void queryClient.invalidateQueries({ queryKey: ["link-jobs"] });
    } catch (e) {
      st.current.linkMsg = e instanceof ApiError && e.detail ? e.detail : errorText(e);
      st.current.linkMsgErr = true;
    }
    st.current.linkBusy = false;
    renderAll();
  }, [tt, errorText, queryClient, renderAll]);

  /* ------------------------------------------------------ TikTok profile */
  const profileMutation = useMutation({
    mutationFn: (offset: number) =>
      fetchTikTokProfile(st.current.ttUsername.trim(), 50, offset),
  });
  const ttBusy = profileMutation.isPending;

  const fetchTtProfile = useCallback(
    async (offset = 0) => {
      const username = st.current.ttUsername.trim();
      if (!username || profileMutation.isPending) return;
      const append = offset > 0;
      st.current.ttMsg = "";
      st.current.ttMsgErr = false;
      renderAll();
      try {
        const data = await profileMutation.mutateAsync(offset);
        st.current.ttLoadedUsername = data.username || username.replace(/^@/, "");
        st.current.ttDisplayName = data.display_name || data.username || "";
        st.current.ttTotal = data.total || 0;
        st.current.ttHasMore = !!data.has_more;
        st.current.ttSkipped = append
          ? st.current.ttSkipped + (data.skipped_slideshows || 0)
          : data.skipped_slideshows || 0;
        st.current.ttVideos = append
          ? [...st.current.ttVideos, ...(data.videos || [])]
          : data.videos || [];
        if (!append) st.current.ttSelected = new Set();
        st.current.ttMsg = "";
      } catch (e) {
        // The server's detail is yt-dlp's real error (422) or the
        // missing-yt-dlp note (503): show it as-is.
        st.current.ttMsg = e instanceof ApiError && e.detail ? e.detail : errorText(e);
        st.current.ttMsgErr = true;
      }
      renderAll();
    },
    [profileMutation, errorText, renderAll],
  );

  const [ttBatchId, setTtBatchId] = useState<string | null>(null);
  const [ttBatchInitial, setTtBatchInitial] = useState<TikTokBatch | null>(null);
  const ttBatchQuery = useQuery({
    queryKey: ["tt-batch", ttBatchId],
    queryFn: () => fetchTikTokBatch(ttBatchId as string),
    enabled: ttBatchId !== null,
    refetchInterval: (query) =>
      !query.state.data || query.state.data.status === "active" ? 2000 : false,
  });
  const ttBatch = ttBatchQuery.data ?? ttBatchInitial;

  const startTtDownload = useCallback(async () => {
    const picked = st.current.ttVideos.filter((v) => st.current.ttSelected.has(v.id));
    if (!picked.length) {
      st.current.ttMsg = tt("ttNeedSelect");
      st.current.ttMsgErr = true;
      renderAll();
      return;
    }
    if (st.current.ttBatchBusy) return;
    st.current.ttBatchBusy = true;
    st.current.ttMsg = "";
    st.current.ttMsgErr = false;
    renderAll();
    try {
      const data = await startTikTokDownload({
        username: st.current.ttLoadedUsername || st.current.ttUsername.trim(),
        video_ids: picked.map((v) => v.id),
        videos: picked.map((v) => ({
          id: v.id,
          title: v.title || null,
          upload_date: v.upload_date || null,
        })),
        name_template: st.current.ttTemplate || DEFAULT_TEMPLATE,
      });
      setTtBatchInitial({
        batch_id: data.batch_id,
        username: data.username,
        status: data.status || "active",
        total: data.total || picked.length,
        counts: {
          queued: picked.length,
          downloading: 0,
          ready: 0,
          failed: 0,
          skipped: data.skipped || 0,
          cancelled: 0,
        },
        items: picked.map((v) => ({
          id: v.id,
          tiktok_id: v.id,
          url: v.url,
          title: v.title,
          upload_date: v.upload_date,
          status: "queued",
          error: null,
          upload_id: null,
          filename: null,
        })),
      });
      setTtBatchId(data.batch_id);
      st.current.ttMsg = tt("ttStarted");
    } catch (e) {
      st.current.ttMsg = e instanceof ApiError && e.detail ? e.detail : errorText(e);
      st.current.ttMsgErr = true;
    }
    st.current.ttBatchBusy = false;
    renderAll();
  }, [tt, errorText, renderAll]);

  const cancelTtBatch = useCallback(async () => {
    if (!ttBatch || ttBatch.status !== "active") return;
    try {
      await cancelTikTokBatch(ttBatch.batch_id);
      st.current.ttMsg = tt("ttCancelled");
      void queryClient.invalidateQueries({ queryKey: ["tt-batch", ttBatch.batch_id] });
    } catch (e) {
      st.current.ttMsg = e instanceof ApiError && e.detail ? e.detail : errorText(e);
      st.current.ttMsgErr = true;
    }
    renderAll();
  }, [ttBatch, tt, errorText, queryClient, renderAll]);

  /* --------------------------------------------------------- one file */
  const sleep = (ms: number) => new Promise((r) => setTimeout(r, ms));
  const tokenHeaders = (it: Item) => ({
    "X-Upload-Token": (it.session as UploadSession).upload_token,
  });

  const probeSession = useCallback(async (it: Item): Promise<number> => {
    const raw = it.sessionKey ? storeGet("localStorage", it.sessionKey) : null;
    if (!raw) return 0;
    try {
      it.session = JSON.parse(raw) as UploadSession;
      const r = await apiFetch(`uploads/${it.session.upload_id}`, { headers: tokenHeaders(it) });
      const s = r.ok ? await readJson<UploadStatus>(r) : null;
      if (s && s.size === it.file.size && s.status === "uploading") return s.offset;
    } catch {
      /* fall through: start a new upload */
    }
    if (it.sessionKey) storeDel("localStorage", it.sessionKey);
    it.session = null;
    return 0;
  }, []);

  const createUpload = useCallback(async (it: Item) => {
    // No checksum here: it is computed in the background and sent when the
    // upload completes (legacy behaviour; the server also accepts it here).
    const body = await apiPost<UploadSession>("uploads", {
      filename: it.file.name,
      size: it.file.size,
    });
    it.session = body;
    if (it.sessionKey) {
      storeSet(
        "localStorage",
        it.sessionKey,
        JSON.stringify({
          upload_id: body.upload_id,
          upload_token: body.upload_token,
          chunk_size: body.chunk_size,
        }),
      );
    }
  }, []);

  const sendBytes = useCallback(
    async (it: Item, offsetIn: number) => {
      const f = it.file;
      const session = it.session as UploadSession;
      let offset = offsetIn;
      let failures = 0;
      it.stage = "uploading";
      it.sent = offset;
      schedule(it);
      while (offset < f.size) {
        if (it.cancelled) throw new Cancelled();
        const end = chunkEnd(offset, f.size, session.chunk_size);
        try {
          const res = await patchUploadChunk({
            uploadId: session.upload_id,
            token: session.upload_token,
            offset,
            blob: f.slice(offset, end),
            onProgress: (loaded) => {
              it.sent = offset + loaded;
              schedule(it);
            },
            onXhr: (x) => {
              it.xhr = x;
            },
          });
          if (res.status === 200) {
            offset = res.body?.offset ?? end;
            failures = 0;
            it.sent = offset;
            it.retryIn = 0;
            schedule(it);
            continue;
          }
          if (res.status === 409) {
            // The server's offset wins; or a write is still finishing.
            const d = res.body?.detail as { offset?: number } | undefined;
            if (d && typeof d === "object" && "offset" in d) {
              offset = d.offset ?? offset;
              it.sent = offset;
              continue;
            }
            const s = await apiFetch(`uploads/${session.upload_id}`, {
              headers: tokenHeaders(it),
            }).then((r) => readJson<UploadStatus>(r));
            if (s && (s.status === "complete" || s.offset >= f.size)) return;
            if (s) offset = s.offset;
            await sleep(500);
            continue;
          }
          throw failFrom(res.status, res.body);
        } catch (e) {
          if (e instanceof Cancelled || e instanceof ApiError) throw e;
          if (e instanceof Error && e.message === "cancelled") throw new Cancelled();
          if (++failures > 8) throw e;
          const wait = Math.min(2 ** failures, 30);
          for (let i = wait; i > 0; i--) {
            it.retryIn = i;
            schedule(it);
            for (let k = 0; k < 4; k++) {
              if (it.cancelled) throw new Cancelled();
              await sleep(250);
            }
          }
          it.retryIn = 0;
          try {
            const s = await apiFetch(`uploads/${session.upload_id}`, {
              headers: tokenHeaders(it),
            }).then((r) => readJson<UploadStatus>(r));
            if (s) {
              offset = s.offset;
              it.sent = offset;
            }
          } catch {
            /* still offline */
          }
        }
      }
    },
    [schedule, failFrom],
  );

  const finish = useCallback(
    async (it: Item, sha: string | null): Promise<UploadComplete> => {
      it.stage = "verifying";
      it.sent = it.file.size;
      schedule(it);
      const headers: Record<string, string> = { ...tokenHeaders(it) };
      let body: string | undefined;
      if (sha) {
        headers["Content-Type"] = "application/json";
        body = JSON.stringify({ sha256: sha });
      }
      const session = it.session as UploadSession;
      const r = await apiFetch(`uploads/${session.upload_id}/complete`, {
        method: "POST",
        headers,
        body,
      });
      const out = await readJson<UploadComplete>(r);
      if (!r.ok) {
        if (r.status === 422 && it.sessionKey) storeDel("localStorage", it.sessionKey);
        throw failFrom(r.status, out);
      }
      if (it.sessionKey) storeDel("localStorage", it.sessionKey);
      return out as UploadComplete;
    },
    [schedule, failFrom],
  );

  /* After a cancel the server may still be finishing the request we
     aborted and answers 409 to a delete until it is done, so ask again
     for a few seconds. */
  const discard = useCallback(async (session: UploadSession) => {
    for (let i = 0; i < 12; i++) {
      try {
        const r = await apiFetch(`uploads/${session.upload_id}`, {
          method: "DELETE",
          headers: { "X-Upload-Token": session.upload_token },
        });
        if (r.status !== 409) return;
      } catch {
        return;
      }
      await sleep(500);
    }
  }, []);

  const runFile = useCallback(
    async (it: Item) => {
      it.state = "active";
      it.stage = "checking";
      it.err = null;
      it.cancelled = false;
      it.resumedPct = 0;
      it.sent = 0;
      it.hashDone = 0;
      it.session = null;
      it.sessionKey = `vu:${it.file.name}:${it.file.size}:${it.file.lastModified}`;
      schedule(it);
      // Start checksumming right away; it runs beside the upload and is
      // only awaited at the very end.
      let hashDone = false;
      const hash = hashItem(it).then(
        (h) => {
          hashDone = true;
          return h;
        },
        () => {
          hashDone = true;
          return null;
        },
      );
      try {
        const offset = await probeSession(it);
        if (!it.session) await createUpload(it);
        else if (offset > 0) it.resumedPct = Math.floor((offset / it.file.size) * 100);
        await sendBytes(it, offset);
        if (!hashDone) {
          it.stage = "hashing";
          schedule(it);
        }
        const sha = await hash; // null if checksumming failed: server computes its own
        if (it.cancelled) throw new Cancelled();
        const result = await finish(it, sha);
        it.result = result;
        it.state = "done";
      } catch (e) {
        if (e instanceof Cancelled || it.cancelled) {
          it.cancelHash?.();
          if (it.session) {
            void discard(it.session);
            if (it.sessionKey) storeDel("localStorage", it.sessionKey);
          }
          it.state = "cancelled";
        } else {
          it.cancelHash?.();
          if (e instanceof ApiError && (e.status === 415 || e.status === 404) && it.sessionKey) {
            storeDel("localStorage", it.sessionKey);
          }
          it.state = "error";
          it.err = e;
        }
      }
      it.xhr = null;
      schedule(it);
    },
    [hashItem, probeSession, createUpload, sendBytes, finish, discard, schedule],
  );

  /* -------------------------------------------------------------- queue */
  const stopRefresh = useCallback(() => {
    if (refreshTimerRef.current) {
      clearInterval(refreshTimerRef.current);
      refreshTimerRef.current = null;
    }
  }, []);
  const startRefresh = useCallback(() => {
    stopRefresh();
    refreshTimerRef.current = setInterval(() => {
      if (st.current.running) renderAll();
    }, 500);
  }, [stopRefresh, renderAll]);

  const endRun = useCallback(() => {
    if (!st.current.running) return;
    st.current.running = false;
    stopRefresh();
    renderAll();
    const done = st.current.items.filter((i) => i.state === "done").length;
    const failed = st.current.items.filter((i) => i.state === "error").length;
    if (failed) setMsg(() => tt("doneSome", { done: String(done), failed: String(failed) }), "error");
    else if (done === 1) setMsg(() => tt("doneOne"), "ok");
    else if (done) setMsg(() => tt("doneAll", { n: String(done) }), "ok");
    else setMsg(() => tt("cancelled"), "note");
  }, [stopRefresh, renderAll, setMsg, tt]);

  const pumpRef = useRef<() => void>(() => {});
  const pump = useCallback(() => {
    if (!st.current.running) return;
    const limit = Number(parallelRef.current) || 1;
    const active = () => st.current.items.filter((i) => i.state === "active").length;
    while (active() < limit) {
      const next = st.current.items.find((i) => i.state === "queued");
      if (!next) break;
      void runFile(next).then(() => pumpRef.current());
      next.state = "active"; // claimed before the first await, so pump never starts it twice
    }
    if (!active() && !st.current.items.some((i) => i.state === "queued")) endRun();
  }, [runFile, endRun]);
  pumpRef.current = pump;

  const startAll = useCallback(() => {
    if (st.current.running) return;
    if (!st.current.items.some((i) => i.state === "queued")) {
      setMsg(() => tt("needFiles"), "error");
      return;
    }
    if (authRequired && !getApiKey().trim()) {
      setMsg(() => tt("needKey"), "error");
      return;
    }
    st.current.running = true;
    setMsg("");
    startRefresh();
    renderAll();
    pump();
  }, [authRequired, setMsg, tt, startRefresh, renderAll, pump]);

  const cancelItem = useCallback(
    (it: Item) => {
      if (it.state === "queued") {
        it.state = "cancelled";
        schedule(it);
        if (st.current.running) pump();
        return;
      }
      if (it.state === "active") {
        it.cancelled = true;
        it.xhr?.abort();
        it.cancelHash?.();
      }
    },
    [schedule, pump],
  );
  const cancelAll = useCallback(() => {
    st.current.running = false;
    stopRefresh(); // stop the queue first so cancelling never starts the next file
    st.current.items.forEach(cancelItem);
    setMsg(() => tt("cancelled"), "note");
    renderAll();
  }, [stopRefresh, cancelItem, setMsg, tt, renderAll]);

  const removeItem = useCallback(
    (it: Item) => {
      const i = st.current.items.indexOf(it);
      if (i < 0 || it.state === "active") return;
      st.current.items.splice(i, 1);
      if (it.thumbUrl) URL.revokeObjectURL(it.thumbUrl);
      renderAll();
    },
    [renderAll],
  );

  const addFiles = useCallback(
    (list: File[]) => {
      for (const f of list) {
        if (
          st.current.items.some(
            (i) =>
              i.file.name === f.name &&
              i.file.size === f.size &&
              i.file.lastModified === f.lastModified &&
              i.state !== "cancelled",
          )
        ) {
          continue;
        }
        const it: Item = {
          id: nextIdRef.current++,
          file: f,
          state: "queued",
          stage: "",
          sent: 0,
          hashDone: 0,
          retryIn: 0,
          resumedPct: 0,
          err: null,
          duration: 0,
          thumbUrl: null,
          result: null,
          session: null,
          sessionKey: null,
          cancelled: false,
          cancelHash: null,
          xhr: null,
        };
        st.current.items.push(it);
        if (f.type.startsWith("video/")) {
          // Local preview frame + duration, from the browser.
          it.thumbUrl = URL.createObjectURL(f);
        }
      }
      renderAll();
      if (st.current.running) pump(); // files added mid-run join the queue
    },
    [renderAll, pump],
  );

  const onRowAction = useCallback(
    (it: Item) => {
      if (it.state === "active" || it.state === "queued") cancelItem(it);
      else removeItem(it);
    },
    [cancelItem, removeItem],
  );

  /* ------------------------------------------------------------- wiring */
  useEffect(() => {
    document.title = t("title") + " · " + t("brand");
  }, [t]);
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape" && openDdRef.current) {
        setOpenDd(null);
        openDdBtnRef.current?.focus();
      }
    };
    const onClick = (e: MouseEvent) => {
      if (openDdRef.current && !(e.target as HTMLElement).closest(".dd")) setOpenDd(null);
    };
    const onBeforeUnload = (e: BeforeUnloadEvent) => {
      if (st.current.running) {
        e.preventDefault();
        e.returnValue = "";
      }
    };
    document.addEventListener("keydown", onKey);
    document.addEventListener("click", onClick);
    window.addEventListener("beforeunload", onBeforeUnload);
    return () => {
      document.removeEventListener("keydown", onKey);
      document.removeEventListener("click", onClick);
      window.removeEventListener("beforeunload", onBeforeUnload);
      stopRefresh();
      if (frameRef.current) (window.cancelAnimationFrame || clearTimeout)(frameRef.current);
    };
  }, [stopRefresh]);

  /* ------------------------------------------------------ derived state */
  const items = st.current.items;
  const running = st.current.running;
  const total = items.reduce((s, i) => s + i.file.size, 0);
  const doneCount = items.filter((i) => i.state === "done").length;
  const anyQueued = items.some((i) => i.state === "queued");
  const anyError = items.some((i) => i.state === "error");
  const anyDoneOrCancelled = items.some((i) => i.state === "done" || i.state === "cancelled");
  const anyDone = items.some((i) => i.state === "done");
  const boxHidden =
    !running &&
    !items.some(
      (i) => i.state === "done" || i.state === "error" || i.state === "cancelled" || i.state === "active",
    );
  const poolText =
    items.length === 1
      ? t("dlPool1", { b: fmtBytes(total) })
      : items.length
        ? t("dlPool", { n: String(items.length), b: fmtBytes(total) })
        : t("dlPool0");
  const hintText = running
    ? t("parallelHint") +
      " — " +
      t("upNow", {
        a: String(items.filter((i) => i.state === "active").length),
        q: String(items.filter((i) => i.state === "queued").length),
      })
    : t("parallelHint");

  const ttVideos = st.current.ttVideos;
  const ttPicked = ttVideos.filter((v) => st.current.ttSelected.has(v.id));
  const ttAllSelected =
    ttVideos.length > 0 && ttVideos.every((v) => st.current.ttSelected.has(v.id));
  const ttBatchActive = !!(ttBatch && ttBatch.status === "active");
  const ttBatchCounts = ttBatch?.counts ?? null;
  const ttPreviewNames = ttPicked.slice(0, 3).map(
    (v, i) =>
      ttRenderName(st.current.ttTemplate, {
        username: st.current.ttLoadedUsername || st.current.ttUsername.trim().replace(/^@/, ""),
        date: v.upload_date || "",
        index: i + 1,
        videoId: v.id,
        title: v.title || "",
      }) + ".mp4",
  );

  const onRetry = () => {
    st.current.items.forEach((i) => {
      if (i.state === "error") {
        i.state = "queued";
        i.sent = 0;
        schedule(i);
      }
    });
    startAll();
  };
  const onClear = () => {
    st.current.items
      .filter((i) => i.state === "done" || i.state === "cancelled")
      .forEach(removeItem);
    setMsg("");
  };

  return (
    <section className="upload-page">
      <p id="msg" role="status" aria-live="polite" className={msg.kind || undefined}>
        {msg.fn()}
      </p>

      <div className="page-head">
        <div className="titles">
          <div className="eyebrow">{t("upEyebrow")}</div>
          <h1>{t("title")}</h1>
          <p className="sub">{t("sub")}</p>
        </div>
        <div className="head-actions">
          <span className="pill plain" id="ovPool">
            {poolText}
          </span>
        </div>
      </div>

      <div className="layout">
        <div>
          <div className="qtabs" role="tablist" aria-label={t("linkTitle") + " / " + t("ttTitle")}>
            <button
              type="button"
              role="tab"
              aria-selected={st.current.tab === "link"}
              className={"qtab" + (st.current.tab === "link" ? " on" : "")}
              onClick={() => {
                st.current.tab = "link";
                renderAll();
              }}
            >
              {t("dlTabLink")}
            </button>
            <button
              type="button"
              role="tab"
              aria-selected={st.current.tab === "tiktok"}
              className={"qtab" + (st.current.tab === "tiktok" ? " on" : "")}
              onClick={() => {
                st.current.tab = "tiktok";
                renderAll();
              }}
            >
              {t("dlTabTiktok")}
            </button>
          </div>

          <div className="linkdl" id="linkPanel" hidden={st.current.tab !== "link"}>
            <h2>{t("linkTitle")}</h2>
            <p className="sub">{t("linkHint")}</p>
            <div className="row">
              <input
                id="linkUrl"
                type="url"
                dir="ltr"
                autoComplete="off"
                spellCheck={false}
                placeholder={t("linkPlaceholder")}
                value={st.current.linkUrl}
                onChange={(e) => {
                  st.current.linkUrl = e.target.value;
                  renderAll();
                }}
                onKeyDown={(e) => {
                  if (e.key === "Enter") {
                    e.preventDefault();
                    void submitLink();
                  }
                }}
              />
              <IconBtn
                id="linkGo"
                className="btn primary icon"
                icon={<DownloadIcon />}
                label={t("linkGo")}
                disabled={st.current.linkBusy}
                onClick={() => void submitLink()}
              />
            </div>
            <p className={"msg" + (st.current.linkMsgErr ? " err" : "")} id="linkMsg">
              {st.current.linkMsg}
            </p>
            <ul id="linkList">
              {linkJobs.map((j) => (
                <li key={j.id || j.url}>
                  {j.status === "ready" ? (
                    <>
                      <span className="t">{j.title || j.url}</span>
                      <span className="ok">{t("linkReady")}</span>
                      <Link to="/dashboard/videos">{t("linkView")}</Link>
                    </>
                  ) : j.status === "failed" ? (
                    <>
                      <span className="t">{j.title || j.url}</span>
                      <span className="bad">{t("linkFailed") + (j.error ? ": " + j.error : "")}</span>
                    </>
                  ) : (
                    <>
                      <span className="spin"></span>
                      <span className="t">{j.title || j.url}</span>
                      <span className="st">
                        {j.status === "queued"
                          ? t("linkQueued")
                          : j.percent != null
                            ? t("linkProgress", {
                                pct: String(Math.round(j.percent)),
                                done: fmtBytes(j.downloaded_bytes || 0),
                                total: fmtBytes(j.total_bytes || j.size_bytes || 0),
                              })
                            : t("linkDownloading")}
                      </span>
                    </>
                  )}
                </li>
              ))}
            </ul>
          </div>

          <div
            className="linkdl tt"
            id="ttPanel"
            hidden={st.current.tab !== "tiktok"}
            aria-busy={ttBusy ? "true" : "false"}
          >
            <h2>{t("ttTitle")}</h2>
            <p className="sub">{t("ttHint")}</p>
            <div className="row">
              <input
                id="ttUsername"
                type="text"
                dir="ltr"
                autoComplete="off"
                spellCheck={false}
                placeholder={t("ttPlaceholder")}
                value={st.current.ttUsername}
                disabled={ttBusy}
                onChange={(e) => {
                  st.current.ttUsername = e.target.value;
                  renderAll();
                }}
                onKeyDown={(e) => {
                  if (e.key === "Enter") {
                    e.preventDefault();
                    void fetchTtProfile(0);
                  }
                }}
              />
              <IconBtn
                id="ttFetch"
                className="btn primary icon"
                icon={<GlobeIcon />}
                label={ttBusy ? t("ttFetching") : t("ttFetch")}
                disabled={ttBusy || !st.current.ttUsername.trim()}
                onClick={() => void fetchTtProfile(0)}
              />
            </div>
            <p className={"msg" + (st.current.ttMsgErr ? " err" : "")} id="ttMsg">
              {ttBusy ? t("ttFetching") : st.current.ttMsg}
            </p>
            {ttVideos.length ? (
              <>
                <p className="tt-found" id="ttFound">
                  {t("ttFound", {
                    name: st.current.ttDisplayName || st.current.ttLoadedUsername,
                    n: String(st.current.ttTotal || ttVideos.length),
                  })}
                </p>
                {st.current.ttTotal > 0 ? (
                  <p className="tt-showing" id="ttShowing">
                    {t("ttShowing", {
                      shown: String(ttVideos.length),
                      total: String(st.current.ttTotal),
                    })}
                  </p>
                ) : null}
                {st.current.ttSkipped > 0 ? (
                  <p className="tt-note" id="ttSkipped">
                    {t("ttSkippedSlideshows", { n: String(st.current.ttSkipped) })}
                  </p>
                ) : null}
                <div className="tt-bar">
                  <label className="chk">
                    <input
                      id="ttSelectAll"
                      type="checkbox"
                      checked={ttAllSelected}
                      onChange={() => {
                        st.current.ttSelected = ttAllSelected
                          ? new Set()
                          : new Set(ttVideos.map((v) => v.id));
                        renderAll();
                      }}
                    />
                    {t("ttSelectAll")}
                  </label>
                  <span className="tt-count" id="ttSelected">
                    {t("ttSelected", { n: String(ttPicked.length) })}
                  </span>
                </div>
                <ul className="ttgrid" id="ttGrid">
                  {ttVideos.map((v) => (
                    <TikTokCard
                      key={v.id}
                      v={v}
                      t={t}
                      selected={st.current.ttSelected.has(v.id)}
                      onToggle={() => {
                        const s = new Set(st.current.ttSelected);
                        if (s.has(v.id)) s.delete(v.id);
                        else s.add(v.id);
                        st.current.ttSelected = s;
                        renderAll();
                      }}
                    />
                  ))}
                  {ttBusy
                    ? [0, 1, 2].map((i) => <TikTokSkeletonCard key={"skel-" + i} />)
                    : null}
                </ul>
                {st.current.ttHasMore ? (
                  // The offset is in PLAYLIST positions, and skipped
                  // slideshows consume positions too — videos-shown alone
                  // would re-fetch already-seen positions (duplicates).
                  <div className="more">
                    <button
                      type="button"
                      id="ttLoadMore"
                      className="btn"
                      disabled={ttBusy}
                      onClick={() => void fetchTtProfile(ttVideos.length + st.current.ttSkipped)}
                    >
                      {t("ttLoadMore")}
                    </button>
                  </div>
                ) : null}
                <div className="tt-name">
                  <label htmlFor="ttTemplate">{t("ttNameLabel")}</label>
                  <input
                    id="ttTemplate"
                    type="text"
                    dir="ltr"
                    autoComplete="off"
                    spellCheck={false}
                    value={st.current.ttTemplate}
                    onChange={(e) => {
                      st.current.ttTemplate = e.target.value;
                      renderAll();
                    }}
                  />
                  <p className="help">
                    {t("ttNameHint", {
                      username: "{username}",
                      date: "{date}",
                      index: "{index}",
                      id: "{id}",
                      title: "{title}",
                      n: "{n}",
                    })}
                  </p>
                  {ttPreviewNames.length ? (
                    <div className="tt-preview">
                      <span>{t("ttPreview")}</span>
                      <ul id="ttPreviewList">
                        {ttPreviewNames.map((n) => (
                          <li key={n} dir="ltr">
                            {n}
                          </li>
                        ))}
                        {ttPicked.length > 3 ? <li key="more">…</li> : null}
                      </ul>
                    </div>
                  ) : null}
                </div>
                <div className="actions tt-actions">
                  <button
                    type="button"
                    id="ttDownload"
                    className="btn primary"
                    disabled={!ttPicked.length || st.current.ttBatchBusy || ttBatchActive}
                    onClick={() => void startTtDownload()}
                  >
                    {ttPicked.length
                      ? t("ttDownloadN", { n: String(ttPicked.length) })
                      : t("ttDownload")}
                  </button>
                  {ttBatchActive ? (
                    <button
                      type="button"
                      id="ttCancel"
                      className="btn outline-danger"
                      onClick={() => void cancelTtBatch()}
                    >
                      {t("ttCancelBatch")}
                    </button>
                  ) : null}
                </div>
              </>
            ) : ttBusy ? (
              <ul className="ttgrid" id="ttGrid" aria-hidden="true">
                {Array.from({ length: 8 }, (_, i) => (
                  <TikTokSkeletonCard key={"skel-" + i} />
                ))}
              </ul>
            ) : st.current.ttLoadedUsername && !st.current.ttMsgErr ? (
              <p className="tt-note" id="ttEmpty">
                {t("ttNoVideos")}
              </p>
            ) : null}
            {ttBatch ? (
              <div className="tt-batch" id="ttBatch">
                {ttBatchCounts ? (
                  <p className="tt-counts" id="ttCounts">
                    {t("ttCounts", {
                      ready: String(ttBatchCounts.ready || 0),
                      downloading: String(ttBatchCounts.downloading || 0),
                      queued: String(ttBatchCounts.queued || 0),
                      failed: String(ttBatchCounts.failed || 0),
                      skipped: String(ttBatchCounts.skipped || 0),
                    })}
                  </p>
                ) : null}
                <ul className="tt-items" id="ttItems">
                  {(ttBatch.items || []).map((it) => (
                    <li key={it.id || it.tiktok_id}>
                      {ttBatchActive || it.status === "downloading" || it.status === "queued" ? (
                        <span className="spin"></span>
                      ) : null}
                      <span className="t">{it.title || it.tiktok_id}</span>
                      <span
                        className={
                          it.status === "ready" ? "ok" : it.status === "failed" ? "bad" : "st"
                        }
                      >
                        {t(`ttSt_${it.status}` as StringKey) + (it.error ? ": " + it.error : "")}
                      </span>
                      {it.status === "ready" ? (
                        <Link to="/dashboard/videos">{t("ttViewLibrary")}</Link>
                      ) : null}
                    </li>
                  ))}
                </ul>
              </div>
            ) : null}
            <p className="tt-rights">{t("ttRights")}</p>
          </div>

          <div
            id="drop"
            tabIndex={0}
            role="button"
            className={st.current.dropOver ? "over" : undefined}
            onClick={() => fileRef.current?.click()}
            onKeyDown={(e) => {
              if (e.key === "Enter" || e.key === " ") {
                e.preventDefault();
                fileRef.current?.click();
              }
            }}
            onDragEnter={(e) => {
              e.preventDefault();
              st.current.dropOver = true;
              renderAll();
            }}
            onDragOver={(e) => {
              e.preventDefault();
              st.current.dropOver = true;
              renderAll();
            }}
            onDragLeave={(e) => {
              e.preventDefault();
              st.current.dropOver = false;
              renderAll();
            }}
            onDrop={(e) => {
              e.preventDefault();
              st.current.dropOver = false;
              renderAll();
              addFiles(Array.from(e.dataTransfer.files));
            }}
          >
            <span className="drop-ic" aria-hidden="true">
              <svg viewBox="0 0 24 24">
                <path d="M12 16V6m0 0 4 4m-4-4L8 10" />
                <path d="M4 16v2a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-2" />
              </svg>
            </span>
            <p id="dropText">{t("drop")}</p>
            <p className="drop-sub">{t("dropSub")}</p>
            <div className="accepted">
              <span className="albl">{t("tAccepted")}</span>
              <span className="fmt">MP4</span>
              <span className="fmt">MOV</span>
              <span className="fmt">MKV</span>
              <span className="fmt">AVI</span>
              <span className="fmt">WebM</span>
              <span className="amax">{t("tMaxFile")}</span>
            </div>
            <input
              id="file"
              ref={fileRef}
              type="file"
              multiple
              accept=".mp4,.m4v,.mov,.mkv,.webm,.avi,video/*"
              hidden
              onChange={(e) => {
                addFiles(Array.from(e.target.files ?? []));
                e.target.value = "";
              }}
            />
          </div>

          <div id="opts">
            <label htmlFor="parallel">{t("parallel")}</label>
            <Dropdown
              id="parallel"
              value={parallel}
              options={PARALLEL_OPTIONS.map((v) => ({ value: v, label: v }))}
              onChange={(v) => {
                setParallel(v);
                parallelRef.current = v;
                storeSet("localStorage", "vu-par", v);
                pump();
              }}
              open={openDd === "parallel"}
              onOpen={() => setOpenDd("parallel")}
              onClose={() => setOpenDd(null)}
              openBtnRef={openDdBtnRef}
            />
            <span id="parallelHint" className="hint">
              {hintText}
            </span>
            <input
              className="filter-input"
              type="search"
              placeholder={t("filterFiles")}
              aria-label={t("filterFiles")}
              value={filterQ}
              onChange={(e) => setFilterQ(e.target.value)}
            />
          </div>

          <ul id="list">
            {items
              .filter(
                (it) =>
                  !filterQ.trim() ||
                  it.file.name.toLowerCase().includes(filterQ.trim().toLowerCase()),
              )
              .map((it) => (
                <FileRow
                  key={it.id}
                  it={it}
                  t={t}
                  fmtBytes={fmtBytes}
                  statusText={statusText}
                  schedule={schedule}
                  onAction={onRowAction}
                />
              ))}
          </ul>

          <div id="progressBox" hidden={boxHidden}>
            <div className="overall">
              <span className="spin" hidden={!running}></span>
              <span className="done-mark" hidden={running || doneCount !== items.length}>
                ✓
              </span>
              <span>
                {t("summary", { done: String(doneCount), total: String(items.length) })}
              </span>
            </div>
          </div>

          <div className="actions">
            <IconBtn
              className="btn primary icon"
              icon={<PlayIcon />}
              label={t("start")}
              hidden={running || !anyQueued}
              onClick={startAll}
            />
            <IconBtn
              className="btn icon"
              icon={<CloseIcon />}
              label={t("cancel")}
              hidden={!running}
              onClick={cancelAll}
            />
            <IconBtn
              className="btn icon"
              icon={<RetryIcon />}
              label={t("retry")}
              hidden={running || !anyError}
              onClick={onRetry}
            />
            <IconBtn
              className="btn icon"
              icon={<TrashIcon />}
              label={t("clear")}
              hidden={!anyDoneOrCancelled}
              onClick={onClear}
            />
            <Link
              className="btn icon"
              to="/dashboard/videos"
              hidden={running || !anyDone}
              title={t("viewVideos")}
              aria-label={t("viewVideos")}
            >
              <EyeIcon />
            </Link>
          </div>
        </div>
      </div>
    </section>
  );
}
