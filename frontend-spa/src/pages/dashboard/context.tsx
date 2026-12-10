import { useQuery, useQueryClient } from "@tanstack/react-query";
import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import type { ReactNode } from "react";
import { useLocation, useNavigate, useSearchParams } from "react-router-dom";
import {
  ApiError,
  cancelJob,
  cancelWaitingJobs,
  deleteContact,
  deleteVideo,
  fetchContacts,
  fetchLogs,
  fetchQueue,
  fetchUploads,
  fetchVideoLink,
  getApiKey,
  pauseQueue,
  regenerateThumbnail,
  renameVideo,
  retryFailedJobs,
  retryJob,
  saveContact,
  streamQueue,
} from "../../api/client";
import type {
  Contact,
  LogLine,
  QueueJob,
  QueuePayload,
  UploadItem,
  UploadsPage,
} from "../../api/client";
import { authRequiredFrom, useHealth, useWhatsAppStatus } from "../../api/hooks";
import { useI18n } from "../../i18n/I18nContext";
import type { StringKey } from "../../i18n/strings";
import { ConfirmDialog, PlayerDialog, Toasts } from "./dialog";
import type { DialogAnswer, DialogConfig, Toast } from "./dialog";
import { LOG_LV, defaultCc, errText, iso, ltr } from "./helpers";
import { CheckDashIcon, CloseDashIcon, PlusDashIcon, RetryDashIcon, TrashFillIcon } from "./icons";
import { pruneThumbs } from "./thumb";

// The dashboard's shared state, ported from the legacy dashboard main.jsx:
// uploads/queue/contacts data with the legacy polling cadences, the
// message line, toasts (queue completion detection), the confirm dialog,
// the player, selection, and every action the six views share. It wraps
// the whole SPA shell so the sidebar counts / recent jobs / top search
// read the same data as the views. URL search params replace the legacy
// hash query (#videos?q=… → /app/dashboard/videos?q=…), with the same
// apply-on-enter / write-on-change behaviour.

export type DashboardView =
  | "overview"
  | "videos"
  | "thumbnails"
  | "dispatcher"
  | "queue"
  | "contacts";

export interface Msg {
  text: string;
  kind: "ok" | "error" | "hint";
  queueLink?: boolean;
}

export interface LogState {
  lines: LogLine[];
  scope: "whatsapp" | "all";
  level: string;
  follow: boolean;
  live: boolean;
}

const PAGE = 24;
const SORTS = ["created_at", "size", "filename", "duration_seconds"];
const STATUSES = ["uploading", "complete", "aborted", "expired", "rejected", "deleted"];
const QSTATUSES = ["queued", "sending", "sent", "failed", "unconfirmed"];

export function viewFromPath(pathname: string): DashboardView | null {
  if (pathname === "/dashboard") return "overview";
  const m = pathname.match(/^\/dashboard\/(videos|thumbnails|dispatcher|queue|contacts)$/);
  return m ? (m[1] as DashboardView) : null;
}

interface DashboardCtx {
  view: DashboardView | null;
  waOn: boolean;
  waKnown: boolean;
  waHealth: string | undefined;
  keyOk: boolean;
  data: UploadsPage | undefined;
  qData: QueuePayload | undefined;
  contacts: Contact[] | null;
  msg: Msg | null;
  showMsg: (text: string, kind?: Msg["kind"], queueLink?: boolean) => void;
  clearMsg: () => void;
  ask: (config: DialogConfig) => Promise<DialogAnswer>;
  toast: (kind: Toast["kind"], title: string, detail?: string) => void;
  // videos filters
  q: string;
  setQ: (q: string) => void;
  statusF: string;
  setStatusF: (s: string) => void;
  sort: string;
  setSort: (s: string) => void;
  order: string;
  setOrder: (o: string) => void;
  auto: boolean;
  setAuto: (a: boolean) => void;
  skip: number;
  setSkip: (n: number) => void;
  topQ: string;
  topSearch: (value: string) => void;
  // queue filters
  qStatus: string;
  setQStatus: (s: string) => void;
  qLimit: number;
  setQLimit: (n: number) => void;
  // selection / cross-view picks
  selected: Set<string>;
  toggleSelect: (id: string, on: boolean) => void;
  selectPageComplete: () => void;
  clearSelection: () => void;
  dpVideos: string[];
  setDpVideos: (ids: string[]) => void;
  thVideoId: string;
  setThVideoId: (id: string) => void;
  extractsTotal: number | null;
  setExtractsTotal: (n: number) => void;
  cc: string;
  setCc: (cc: string) => void;
  // logs
  logs: LogState;
  setLogScope: (s: "whatsapp" | "all") => void;
  setLogLevel: (level: string) => void;
  setLogFollow: (follow: boolean) => void;
  // actions
  videoLink: (item: UploadItem, inline: boolean) => Promise<string>;
  download: (item: UploadItem) => void;
  downloadWa: (item: UploadItem) => void;
  play: (item: UploadItem) => void;
  rename: (item: UploadItem) => void;
  newThumb: (item: UploadItem) => void;
  removeVideo: (item: UploadItem) => void;
  jobAction: (job: QueueJob, what: "cancel" | "retry") => void;
  cancelAll: () => void;
  togglePause: () => void;
  retryFailed: () => void;
  openDispatch: (ids: string[]) => void;
  openThumbs: (id: string) => void;
  addContact: (phone: string, name: string | null) => Promise<string | null>;
  saveContactEdit: (
    oldPhone: string,
    phone: string,
    name: string | null,
  ) => Promise<string | null>;
  removeContact: (contact: Contact) => void;
  refreshUploads: () => void;
  refreshQueue: () => void;
  refreshContacts: () => void;
}

const Ctx = createContext<DashboardCtx | null>(null);

export function useDashboard(): DashboardCtx {
  const ctx = useContext(Ctx);
  if (!ctx) throw new Error("useDashboard outside DashboardProvider");
  return ctx;
}

export function DashboardProvider({ children }: { children: ReactNode }) {
  const { t } = useI18n();
  const location = useLocation();
  const navigate = useNavigate();
  const [searchParams, setSearchParams] = useSearchParams();
  const queryClient = useQueryClient();
  const view = viewFromPath(location.pathname);
  const onDashboard = view !== null;

  const health = useHealth();
  const waStatus = useWhatsAppStatus();
  const authRequired = authRequiredFrom(health.data);
  const hasKey = getApiKey().trim() !== "";
  const authReady = health.data !== undefined && (!authRequired || hasKey);
  const waHealth = health.data?.whatsapp;
  const waOn = waStatus.data
    ? waStatus.data.enabled
    : waHealth !== undefined
      ? waHealth !== "disabled"
      : false;
  const waKnown = waStatus.data !== undefined || waHealth !== undefined;

  // ---- UI state (legacy main.jsx state) -----------------------------------
  const [q, setQState] = useState("");
  const [topQ, setTopQ] = useState("");
  const [statusF, setStatusFState] = useState("");
  const [sort, setSortState] = useState("created_at");
  const [order, setOrderState] = useState("desc");
  const [auto, setAuto] = useState(true);
  const [skip, setSkip] = useState(0);
  const [qStatus, setQStatusState] = useState("");
  const [qLimit, setQLimit] = useState(40);
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [dpVideos, setDpVideos] = useState<string[]>([]);
  const dpVideosRef = useRef<string[]>([]);
  dpVideosRef.current = dpVideos;
  const [thVideoId, setThVideoId] = useState("");
  const [extractsTotal, setExtractsTotal] = useState<number | null>(null);
  const [cc, setCcState] = useState(defaultCc());
  const [msg, setMsg] = useState<Msg | null>(null);
  const [toasts, setToasts] = useState<Toast[]>([]);
  const [dialog, setDialog] = useState<{
    config: DialogConfig;
    resolve: (a: DialogAnswer) => void;
  } | null>(null);
  const [playerSrc, setPlayerSrc] = useState<string | null>(null);
  const [logLines, setLogLines] = useState<LogLine[]>([]);
  const [logScope, setLogScope] = useState<"whatsapp" | "all">("whatsapp");
  const [logLevel, setLogLevel] = useState("");
  const [logFollow, setLogFollow] = useState(true);
  const [logLive, setLogLive] = useState(false);

  const showMsg = useCallback((text: string, kind: Msg["kind"] = "ok", queueLink = false) => {
    setMsg({ text, kind, queueLink });
  }, []);
  const clearMsg = useCallback(() => setMsg(null), []);

  const toast = useCallback((kind: Toast["kind"], title: string, detail?: string) => {
    const id = Date.now() + Math.random();
    setToasts((prev) => [...prev.slice(-3), { id, kind, title, detail }]);
    window.setTimeout(
      () => setToasts((prev) => prev.filter((x) => x.id !== id)),
      kind === "ok" ? 6000 : 14000,
    );
  }, []);

  const ask = useCallback(
    (config: DialogConfig) =>
      new Promise<DialogAnswer>((resolve) => setDialog({ config, resolve })),
    [],
  );

  // ---- data queries ---------------------------------------------------------
  const uploads = useQuery({
    queryKey: ["uploads", q, statusF, sort, order, skip],
    queryFn: () =>
      fetchUploads({ limit: PAGE, skip, sort, order, status: statusF || undefined, q: q || undefined }),
    enabled: onDashboard && authReady,
    refetchInterval: (query) => {
      if (!auto) return false;
      const d = query.state.data;
      const live =
        !!d &&
        d.items.some(
          (i) => i.status === "uploading" || i.thumbnail_status === "pending",
        );
      if (live && view === "videos") return 2500;
      if (view === "queue") return 30000;
      return 20000;
    },
  });
  const data = uploads.data;
  const keyOk = uploads.isSuccess
    ? true
    : uploads.error instanceof ApiError && uploads.error.status === 401
      ? false
      : hasKey && waStatus.isSuccess;

  // Empty page past the end (deletions): step back one page, like legacy.
  useEffect(() => {
    if (data && data.items.length === 0 && skip > 0) setSkip(Math.max(0, skip - PAGE));
  }, [data, skip]);
  useEffect(() => {
    if (data) pruneThumbs(data.items);
  }, [data]);
  // A successful load clears an error/hint message (legacy load()).
  const msgRef = useRef<Msg | null>(null);
  msgRef.current = msg;
  useEffect(() => {
    if (uploads.isSuccess && msgRef.current && msgRef.current.kind !== "ok") setMsg(null);
  }, [uploads.isSuccess, uploads.dataUpdatedAt]);

  const queue = useQuery({
    queryKey: ["queue", view === "queue", qStatus, qLimit],
    queryFn: async () => {
      // Legacy always fetched the unfiltered list first (completion
      // toasts + sidebar counts), then the filtered page for display.
      const all = await fetchQueue({
        limit: view === "queue" && !qStatus ? qLimit : 40,
      });
      const display =
        view === "queue" && qStatus
          ? await fetchQueue({ limit: qLimit, status: qStatus })
          : all;
      return { display, allJobs: all.jobs };
    },
    enabled: waOn && authReady,
    refetchInterval: (query) => {
      if (!auto || !waOn) return false;
      const counts = query.state.data?.display.counts;
      if (counts && (counts["sending"] ?? 0) > 0) return 1000;
      if (counts && (counts["queued"] ?? 0) > 0) return 2500;
      return 15000;
    },
  });
  const qData = queue.data?.display;

  const contactsQuery = useQuery({
    queryKey: ["contacts"],
    queryFn: fetchContacts,
    enabled: waOn && authReady,
  });
  const contacts = contactsQuery.data ? contactsQuery.data.contacts : null;

  const refreshUploads = useCallback(() => {
    void queryClient.invalidateQueries({ queryKey: ["uploads"] });
  }, [queryClient]);
  const refreshQueue = useCallback(() => {
    void queryClient.invalidateQueries({ queryKey: ["queue"] });
  }, [queryClient]);
  const refreshContacts = useCallback(() => {
    void queryClient.invalidateQueries({ queryKey: ["contacts"] });
  }, [queryClient]);

  // ---- completion toasts (legacy detect) ------------------------------------
  const seenRef = useRef<Map<number, string> | null>(null);
  const maxIdRef = useRef(0);
  const allJobs = queue.data?.allJobs;
  useEffect(() => {
    if (!allJobs) return;
    const jobs = allJobs;
    if (seenRef.current === null) {
      seenRef.current = new Map(jobs.map((j) => [j.id, j.status]));
      maxIdRef.current = jobs.reduce((m, j) => Math.max(m, j.id), 0);
      return;
    }
    const seen = seenRef.current;
    const prevMax = maxIdRef.current;
    const finished = jobs.filter((j) => {
      const was = seen.get(j.id);
      return (
        (was !== undefined && was !== j.status && (was === "queued" || was === "sending")) ||
        (was === undefined && j.id > prevMax)
      );
    });
    seenRef.current = new Map(jobs.map((j) => [j.id, j.status]));
    maxIdRef.current = jobs.reduce((m, j) => Math.max(m, j.id), prevMax);
    if (!onDashboard) return; // toasts are a dashboard behaviour
    const sent = finished.filter((j) => j.status === "sent");
    const failed = finished.filter((j) => j.status === "failed");
    const unconf = finished.filter((j) => j.status === "unconfirmed");
    if (sent.length > 2) {
      toast("ok", t("toastSentMany", { n: String(sent.length) }));
    } else {
      for (const j of sent) {
        toast(
          "ok",
          t("toastSent", { name: iso(j.filename || j.upload_id) }),
          t("toastSentTo", { to: ltr(j.to) }) +
            (j.sent_as
              ? " · " + t("sentAs", { kind: t(("kind_" + j.sent_as) as StringKey) })
              : ""),
        );
      }
    }
    for (const j of [...failed].reverse().slice(0, 3)) {
      toast(
        "error",
        t("toastFailed", { name: iso(j.filename || j.upload_id) }),
        j.error || undefined,
      );
    }
    for (const j of [...unconf].reverse().slice(0, 3)) {
      toast("warn", t("toastCheck", { name: iso(j.filename || j.upload_id) }), t("toastCheckHint"));
    }
  }, [allJobs, onDashboard, t, toast]);

  // ---- boot hints -------------------------------------------------------------
  const hintShownRef = useRef(false);
  useEffect(() => {
    if (!onDashboard) return;
    if (health.isError && !hintShownRef.current) {
      hintShownRef.current = true;
      showMsg(t("eNet"), "error");
    } else if (health.data && authRequired && !hasKey) {
      showMsg(t("dashNeedKey"), "hint");
    }
  }, [onDashboard, health.isError, health.data, authRequired, hasKey, showMsg, t]);

  // Queue/dispatcher need WhatsApp on (legacy hash guard). Contacts was
  // never gated in legacy, so it is not gated here either.
  useEffect(() => {
    if (waKnown && !waOn && (view === "queue" || view === "dispatcher")) {
      navigate("/dashboard", { replace: true });
    }
  }, [waKnown, waOn, view, navigate]);

  // ---- URL <-> state sync (legacy hash query) ---------------------------------
  const search = searchParams.toString();
  const lastWrittenRef = useRef<string | null>(null);
  const lastAppliedRef = useRef<string | null>(null);
  const [, forceTick] = useState(0);
  const pathname = location.pathname;
  useEffect(() => {
    if (!onDashboard) return;
    // A stale closure from the previous view must never write its params
    // over a navigation that already happened (rail-button dispatch:
    // setState commits urgently, Router navigates in a transition).
    if (window.location.pathname !== pathname) return;
    if (search !== lastWrittenRef.current && search !== lastAppliedRef.current) {
      // External navigation (link, refresh, back button): apply the
      // params like legacy applyHash — present params set state, absent
      // ones keep the current UI state.
      lastAppliedRef.current = search;
      const p = new URLSearchParams(search);
      if (view === "videos" && search) {
        setQState(p.get("q") || "");
        const st = p.get("status") || "";
        setStatusFState(STATUSES.includes(st) ? st : "");
        const so = p.get("sort") || "created_at";
        setSortState(SORTS.includes(so) ? so : "created_at");
        setOrderState(p.get("order") === "asc" ? "asc" : "desc");
        const page = Math.max(1, parseInt(p.get("page") || "1", 10) || 1);
        setSkip((page - 1) * PAGE);
      } else if (view === "queue" && search) {
        const st = p.get("status") || "";
        setQStatusState(QSTATUSES.includes(st) ? st : "");
      } else if (view === "thumbnails" && p.get("video")) {
        setThVideoId(p.get("video") as string);
      } else if (view === "dispatcher" && p.get("video")) {
        setDpVideos((p.get("video") as string).split(",").filter(Boolean));
      }
      forceTick((n) => n + 1); // re-run to normalize the URL from state
      return;
    }
    const p = new URLSearchParams();
    if (view === "videos") {
      p.set("q", q);
      p.set("status", statusF);
      p.set("sort", sort);
      p.set("order", order);
      p.set("page", String(Math.floor(skip / PAGE) + 1));
    } else if (view === "queue" && qStatus) {
      p.set("status", qStatus);
    } else if (view === "thumbnails" && thVideoId) {
      p.set("video", thVideoId);
    } else if (view === "dispatcher" && dpVideos.length) {
      p.set("video", dpVideos.join(","));
    }
    const next = p.toString();
    if (next !== search) {
      lastWrittenRef.current = next;
      setSearchParams(p, { replace: true });
    }
  }, [
    onDashboard,
    pathname,
    view,
    search,
    q,
    statusF,
    sort,
    order,
    skip,
    qStatus,
    thVideoId,
    dpVideos,
    setSearchParams,
  ]);

  // ---- logs: seed + SSE stream with polling fallback (legacy) -----------------
  useEffect(() => {
    if (view !== "queue" || !authReady) {
      setLogLive(false);
      return;
    }
    let stopped = false;
    let pollTimer: number | undefined;
    let retryTimer: number | undefined;
    const controller = new AbortController();
    const matches = (l: LogLine): boolean =>
      (logScope === "all" || (l.logger || "").includes("whatsapp")) &&
      (!logLevel || (LOG_LV[l.level] ?? 0) >= (LOG_LV[logLevel] ?? 0));
    const seed = async (): Promise<void> => {
      try {
        const d = await fetchLogs({
          limit: 200,
          logger: logScope === "whatsapp" ? "whatsapp" : undefined,
          level: logLevel || undefined,
        });
        if (!stopped) setLogLines(d.logs.filter(matches).slice(-200));
      } catch {
        // keep what is shown; the poll/stream retry covers recovery
      }
    };
    let lastInvalidate = 0;
    let invalidateTimer: number | undefined;
    const onQueueEvent = (): void => {
      // Legacy ignored `event: queue` and polled; the SPA uses it to
      // refresh the queue query live (throttled — progress events are
      // coalesced server-side to ~0.3 s, 0.8 s here is plenty).
      const now = Date.now();
      const wait = 800 - (now - lastInvalidate);
      if (wait <= 0) {
        lastInvalidate = now;
        refreshQueue();
      } else if (invalidateTimer === undefined) {
        invalidateTimer = window.setTimeout(() => {
          invalidateTimer = undefined;
          lastInvalidate = Date.now();
          refreshQueue();
        }, wait);
      }
    };
    const fallback = (): void => {
      if (stopped) return;
      setLogLive(false);
      if (pollTimer === undefined) {
        pollTimer = window.setInterval(() => void seed(), 5000);
      }
      if (retryTimer === undefined) {
        retryTimer = window.setTimeout(() => {
          retryTimer = undefined;
          void connect();
        }, 5000);
      }
    };
    const connect = async (): Promise<void> => {
      // The stream authenticates with the X-API-Key header (fetch-based,
      // see streamQueue). "Live" flips on the first event — the server
      // sends a queue snapshot immediately on connect — and any failure
      // or stream end drops to the legacy fallback: seed-poll every 5 s
      // and retry the stream every 5 s.
      let sawEvent = false;
      const markLive = (): void => {
        if (sawEvent) return;
        sawEvent = true;
        setLogLive(true);
        if (pollTimer !== undefined) window.clearInterval(pollTimer);
        pollTimer = undefined;
        if (retryTimer !== undefined) window.clearTimeout(retryTimer);
        retryTimer = undefined;
      };
      try {
        await streamQueue(
          {
            onQueue: () => {
              markLive();
              onQueueEvent();
            },
            onLog: (lines) => {
              markLive();
              const fresh = lines.filter(matches);
              if (fresh.length) {
                setLogLines((prev) => [...prev, ...fresh].slice(-200));
              }
            },
          },
          controller.signal,
        );
        if (!stopped && !controller.signal.aborted) fallback();
      } catch {
        if (!stopped && !controller.signal.aborted) fallback();
      }
    };
    void seed();
    void connect();
    return () => {
      stopped = true;
      controller.abort();
      if (pollTimer !== undefined) window.clearInterval(pollTimer);
      if (retryTimer !== undefined) window.clearTimeout(retryTimer);
      if (invalidateTimer !== undefined) window.clearTimeout(invalidateTimer);
      setLogLive(false);
    };
  }, [view, authReady, logScope, logLevel, refreshQueue]);

  // ---- filter setters (legacy: changing a filter resets the page) -------------
  const setQ = useCallback((v: string) => {
    setQState(v);
    setSkip(0);
  }, []);
  const setStatusF = useCallback((v: string) => {
    setStatusFState(v);
    setSkip(0);
  }, []);
  const setSort = useCallback((v: string) => {
    setSortState(v);
    setSkip(0);
  }, []);
  const setOrder = useCallback((v: string) => {
    setOrderState(v);
    setSkip(0);
  }, []);
  const setQStatus = useCallback((v: string) => {
    setQStatusState(v);
    setQLimit(40);
  }, []);
  useEffect(() => setTopQ(q), [q]);
  const topTimerRef = useRef<number | undefined>(undefined);
  const topSearch = useCallback(
    (value: string) => {
      setTopQ(value);
      if (topTimerRef.current !== undefined) window.clearTimeout(topTimerRef.current);
      topTimerRef.current = window.setTimeout(() => {
        setQ(value);
        if (view !== "videos") navigate("/dashboard/videos");
      }, 250);
    },
    [setQ, view, navigate],
  );

  const setCc = useCallback((v: string) => {
    setCcState(v);
    try {
      localStorage.setItem("vu-cc", v);
    } catch {
      // private mode: the choice just does not persist
    }
  }, []);

  // ---- selection ---------------------------------------------------------------
  const toggleSelect = useCallback((id: string, on: boolean) => {
    setSelected((prev) => {
      const next = new Set(prev);
      if (on) next.add(id);
      else next.delete(id);
      return next;
    });
  }, []);
  const selectPageComplete = useCallback(() => {
    setSelected((prev) => {
      const next = new Set(prev);
      for (const i of data?.items ?? []) {
        if (i.status === "complete") next.add(i.upload_id);
      }
      return next;
    });
  }, [data]);
  const clearSelection = useCallback(() => setSelected(new Set()), []);

  // ---- actions -------------------------------------------------------------------
  const fail = useCallback(
    (e: unknown) => {
      const detail = e instanceof ApiError ? e.detail : "";
      showMsg(detail || errText(t)(e), "error");
    },
    [showMsg, t],
  );

  const signedUrl = useCallback(async (item: UploadItem, inline: boolean): Promise<string> => {
    const link = await fetchVideoLink(item.upload_id);
    const url = new URL(link.url, window.location.origin);
    if (inline) url.searchParams.set("disposition", "inline");
    return url.toString();
  }, []);

  const download = useCallback(
    (item: UploadItem) => {
      void (async () => {
        try {
          const url = await signedUrl(item, false);
          const a = document.createElement("a");
          a.href = url;
          a.download = item.filename;
          document.body.appendChild(a);
          a.click();
          a.remove();
          showMsg(t("dlStarted"));
        } catch (e) {
          fail(e);
        }
      })();
    },
    [signedUrl, showMsg, t, fail],
  );

  const downloadWa = useCallback(
    (item: UploadItem) => {
      void (async () => {
        try {
          const url = new URL(await signedUrl(item, false));
          url.searchParams.set("variant", "whatsapp");
          const a = document.createElement("a");
          a.href = url.toString();
          a.download = item.filename.replace(/\.[^.]+$/, "") + ".mp4";
          document.body.appendChild(a);
          a.click();
          a.remove();
          showMsg(t("dlStarted"));
        } catch (e) {
          fail(e);
        }
      })();
    },
    [signedUrl, showMsg, t, fail],
  );

  const play = useCallback(
    (item: UploadItem) => {
      void (async () => {
        try {
          setPlayerSrc(await signedUrl(item, true));
        } catch (e) {
          fail(e);
        }
      })();
    },
    [signedUrl, fail],
  );

  const rename = useCallback(
    (item: UploadItem) => {
      void (async () => {
        const answer = await ask({
          title: t("renameTitle"),
          text: t("renameText"),
          input: item.title || item.filename,
          inputLabel: t("rename"),
          yes: t("save"),
          icon: <CheckDashIcon />,
        });
        if (typeof answer !== "string") return;
        try {
          await renameVideo(item.upload_id, answer.trim());
          showMsg(t("renamed"));
          refreshUploads();
        } catch (e) {
          fail(e);
        }
      })();
    },
    [ask, t, showMsg, refreshUploads, fail],
  );

  const newThumb = useCallback(
    (item: UploadItem) => {
      void (async () => {
        const answer = await ask({
          title: t("thumbTitle"),
          text: t("thumbText"),
          input: String(item.duration_seconds ? Math.round(item.duration_seconds / 10) : 0),
          inputLabel: t("thumbInput"),
          yes: t("create"),
          icon: <PlusDashIcon />,
        });
        if (typeof answer !== "string") return;
        try {
          await regenerateThumbnail(item.upload_id, Number(answer) || 0);
          showMsg(t("thumbDone"));
          refreshUploads();
        } catch (e) {
          fail(e);
        }
      })();
    },
    [ask, t, showMsg, refreshUploads, fail],
  );

  const removeVideo = useCallback(
    (item: UploadItem) => {
      void (async () => {
        const answer = await ask({
          title: t("delTitle"),
          text: t("delText", { name: iso(item.title || item.filename) }),
          yes: t("del"),
          icon: <TrashFillIcon />,
          danger: true,
        });
        if (answer !== true) return;
        try {
          await deleteVideo(item.upload_id);
          setSelected((prev) => {
            const next = new Set(prev);
            next.delete(item.upload_id);
            return next;
          });
          showMsg(t("deleted"));
          refreshUploads();
        } catch (e) {
          fail(e);
        }
      })();
    },
    [ask, t, showMsg, refreshUploads, fail],
  );

  const jobAction = useCallback(
    (job: QueueJob, what: "cancel" | "retry") => {
      void (async () => {
        if (what === "retry" && job.status === "unconfirmed") {
          const answer = await ask({
            title: t("retryTitle"),
            text: t("retryText", { name: iso(job.filename || ""), to: ltr(job.to) }),
            yes: t("retryYes"),
            icon: <RetryDashIcon />,
            danger: true,
          });
          if (answer !== true) return;
        }
        try {
          if (what === "cancel") await cancelJob(job.id);
          else await retryJob(job.id);
          showMsg(what === "cancel" ? t("dashCancelled") : t("retried"));
          refreshQueue();
        } catch (e) {
          fail(e);
        }
      })();
    },
    [ask, t, showMsg, refreshQueue, fail],
  );

  const cancelAll = useCallback(() => {
    void (async () => {
      const answer = await ask({
        title: t("cancelAllTitle"),
        text: t("cancelAllText"),
        yes: t("cancelAllYes"),
        icon: <CloseDashIcon />,
        danger: true,
      });
      if (answer !== true) return;
      try {
        await cancelWaitingJobs();
        showMsg(t("dashCancelled"));
        refreshQueue();
      } catch (e) {
        fail(e);
      }
    })();
  }, [ask, t, showMsg, refreshQueue, fail]);

  const togglePause = useCallback(() => {
    void (async () => {
      const wasPaused = !!qData?.user_paused;
      try {
        await pauseQueue(!wasPaused);
        showMsg(wasPaused ? t("qResumedMsg") : t("qPausedMsg"));
        refreshQueue();
      } catch (e) {
        fail(e);
      }
    })();
  }, [qData, t, showMsg, refreshQueue, fail]);

  const retryFailed = useCallback(() => {
    void (async () => {
      try {
        const d = await retryFailedJobs();
        showMsg(t("retriedMany", { n: String(d.retried) }));
        refreshQueue();
      } catch (e) {
        fail(e);
      }
    })();
  }, [t, showMsg, refreshQueue, fail]);

  const openDispatch = useCallback(
    (ids: string[]) => {
      const next = [...new Set([...dpVideosRef.current, ...ids])];
      setDpVideos(next);
      navigate(`/dashboard/dispatcher?video=${next.join(",")}`);
    },
    [navigate],
  );
  const openThumbs = useCallback(
    (id: string) => {
      setThVideoId(id);
      navigate(`/dashboard/thumbnails?video=${id}`);
    },
    [navigate],
  );

  const addContact = useCallback(
    async (phone: string, name: string | null): Promise<string | null> => {
      try {
        await saveContact(phone, name);
        showMsg(t("cAdded"));
        refreshContacts();
        return null;
      } catch (e) {
        return (e instanceof ApiError && e.detail) || errText(t)(e);
      }
    },
    [showMsg, t, refreshContacts],
  );

  const saveContactEdit = useCallback(
    async (oldPhone: string, phone: string, name: string | null): Promise<string | null> => {
      try {
        const saved = await saveContact(phone, name);
        if (saved.phone !== oldPhone) await deleteContact(oldPhone);
        showMsg(t("cUpdated"));
        refreshContacts();
        return null;
      } catch (e) {
        return (e instanceof ApiError && e.detail) || errText(t)(e);
      }
    },
    [showMsg, t, refreshContacts],
  );

  const removeContact = useCallback(
    (contact: Contact) => {
      void (async () => {
        const answer = await ask({
          title: t("cDelTitle"),
          text: t("cDelText", {
            name: (contact.name ? contact.name + " · " : "") + "+" + contact.phone,
          }),
          yes: t("del"),
          icon: <TrashFillIcon />,
          danger: true,
        });
        if (answer !== true) return;
        try {
          await deleteContact(contact.phone);
          showMsg(t("cDeleted"));
          refreshContacts();
        } catch (e) {
          fail(e);
        }
      })();
    },
    [ask, t, showMsg, refreshContacts, fail],
  );

  const value = useMemo<DashboardCtx>(
    () => ({
      view,
      waOn,
      waKnown,
      waHealth,
      keyOk,
      data,
      qData,
      contacts,
      msg,
      showMsg,
      clearMsg,
      ask,
      toast,
      q,
      setQ,
      statusF,
      setStatusF,
      sort,
      setSort,
      order,
      setOrder,
      auto,
      setAuto,
      skip,
      setSkip,
      topQ,
      topSearch,
      qStatus,
      setQStatus,
      qLimit,
      setQLimit,
      selected,
      toggleSelect,
      selectPageComplete,
      clearSelection,
      dpVideos,
      setDpVideos,
      thVideoId,
      setThVideoId,
      extractsTotal,
      setExtractsTotal,
      cc,
      setCc,
      logs: { lines: logLines, scope: logScope, level: logLevel, follow: logFollow, live: logLive },
      setLogScope,
      setLogLevel,
      setLogFollow,
      videoLink: signedUrl,
      download,
      downloadWa,
      play,
      rename,
      newThumb,
      removeVideo,
      jobAction,
      cancelAll,
      togglePause,
      retryFailed,
      openDispatch,
      openThumbs,
      addContact,
      saveContactEdit,
      removeContact,
      refreshUploads,
      refreshQueue,
      refreshContacts,
    }),
    [
      view, waOn, waKnown, waHealth, keyOk, data, qData, contacts, msg, showMsg,
      clearMsg, ask, toast, q, setQ, statusF, setStatusF, sort, setSort, order,
      setOrder, auto, skip, topQ, topSearch, qStatus, setQStatus, qLimit, selected,
      toggleSelect, selectPageComplete, clearSelection, dpVideos, thVideoId,
      extractsTotal, cc, setCc, logLines, logScope, logLevel, logFollow, logLive,
      signedUrl, download, downloadWa, play, rename, newThumb, removeVideo, jobAction,
      cancelAll, togglePause, retryFailed, openDispatch, openThumbs, addContact,
      saveContactEdit, removeContact, refreshUploads, refreshQueue, refreshContacts,
    ],
  );

  return (
    <Ctx.Provider value={value}>
      {children}
      <div className="dashboard-page">
        <Toasts
          toasts={toasts}
          onDismiss={(id) => setToasts((prev) => prev.filter((x) => x.id !== id))}
        />
        {dialog ? (
          <ConfirmDialog
            config={dialog.config}
            onAnswer={(answer) => {
              const resolve = dialog.resolve;
              setDialog(null);
              resolve(answer);
            }}
          />
        ) : null}
        <PlayerDialog src={playerSrc} onClose={() => setPlayerSrc(null)} />
      </div>
    </Ctx.Provider>
  );
}
