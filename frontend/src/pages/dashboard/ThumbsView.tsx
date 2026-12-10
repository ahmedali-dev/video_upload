import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useCallback, useEffect, useRef, useState } from "react";
import { Link } from "react-router-dom";
import {
  ApiError,
  apiBlob,
  cancelWaitingJobs,
  deleteExtract,
  downloadExtractsZip,
  extractFrames,
  fetchExtracts,
  fetchQueue,
  retryJob,
  sendWhatsAppImages,
  setPrimaryThumbnail,
} from "../../api/client";
import type { ExtractRecord } from "../../api/client";
import { useI18n } from "../../i18n/I18nContext";
import { CAPTION_MAX } from "./caption";
import { useDashboard } from "./context";
import { Dropdown } from "../../components/Dropdown";
import {
  cssVar,
  errText,
  fmtDur,
  looksLikeNumber,
  ltr,
  normNum,
  parseNumbers,
  thParseTime,
} from "./helpers";
import {
  CheckAllIcon,
  CheckNoneIcon,
  ClockIcon,
  CloseDashIcon,
  CursorIcon,
  DownIcon,
  FilmIcon,
  GridIcon,
  IconBtn,
  ListIcon,
  PlusDashIcon,
  RetryDashIcon,
  SendDashIcon,
  SlidersIcon,
  StarIcon,
  StepBackIcon,
  StepFwdIcon,
  TrashFillIcon,
} from "./icons";

// Thumbnails view, ported from the legacy ThumbsView.jsx: extract frames
// at chosen timestamps, gallery with primary/delete/zip, send frames to
// WhatsApp numbers with batch progress.
const thBlobs = new Map<string, string | null>();
async function thImgUrl(id: string): Promise<string | null> {
  const hit = thBlobs.get(id);
  if (hit !== undefined) return hit;
  let url: string | null = null;
  try {
    url = URL.createObjectURL(await apiBlob("extracts/" + id));
  } catch {
    url = null;
  }
  thBlobs.set(id, url);
  return url;
}

function ThTile(props: {
  rec: ExtractRecord;
  picked: boolean;
  onToggle: (id: string, on: boolean) => void;
  onDelete: (id: string) => void;
  onOpen: () => void;
}) {
  const { fmtBytes } = useI18n();
  const { rec } = props;
  const [src, setSrc] = useState<string | null>(null);
  useEffect(() => {
    let live = true;
    void thImgUrl(rec.id).then((u) => {
      if (live) setSrc(u);
    });
    return () => {
      live = false;
    };
  }, [rec.id]);
  return (
    <div className={"th-tile" + (props.picked ? " picked" : "")}>
      <img alt={rec.filename} loading="lazy" src={src || undefined} onClick={props.onOpen} />
      <input
        type="checkbox"
        className="th-check"
        checked={props.picked}
        aria-label={"Select " + rec.filename}
        onChange={(e) => props.onToggle(rec.id, e.target.checked)}
      />
      <button
        type="button"
        className="th-del"
        aria-label={"Delete " + rec.filename}
        onClick={(e) => {
          e.stopPropagation();
          props.onDelete(rec.id);
        }}
      >
        <span aria-hidden="true">
          <CloseDashIcon />
        </span>
      </button>
      <div className="th-tmeta">
        <b>{fmtDur(rec.timestamp)}</b>
        <span className="th-fn" dir="auto">
          {rec.filename}
        </span>
        <span>{`${rec.width || "?"}×${rec.height || "?"} · ${fmtBytes(rec.size_bytes || 0)}`}</span>
      </div>
      {rec.primary ? <span className="th-primary">★</span> : null}
    </div>
  );
}

export function ThumbsView() {
  const { t, fmtBytes } = useI18n();
  const dash = useDashboard();
  const queryClient = useQueryClient();
  const { data, thVideoId, setThVideoId } = dash;
  const [thDur, setThDur] = useState(0);
  const [thTimes, setThTimes] = useState<Set<number>>(new Set());
  const [thMode, setThMode] = useState("manual");
  const [thSel, setThSel] = useState<Set<string>>(new Set());
  const [thFilter, setThFilter] = useState("video");
  const [thFmt, setThFmt] = useState("jpg");
  const [thRes, setThRes] = useState("");
  const [thQuality, setThQuality] = useState(90);
  const [thEvery, setThEvery] = useState("5");
  const [thEvenN, setThEvenN] = useState("10");
  const [thFrom, setThFrom] = useState("");
  const [thTo, setThTo] = useState("");
  const [thRangeN, setThRangeN] = useState("5");
  const [thAt, setThAt] = useState("");
  const [thErr, setThErr] = useState("");
  const [thSendErr, setThSendErr] = useState("");
  const [thNums, setThNums] = useState("");
  const [thCap, setThCap] = useState("");
  const [thBatch, setThBatch] = useState<string | null>(null);
  const [extracting, setExtracting] = useState(false);
  const [sending, setSending] = useState(false);
  const [light, setLight] = useState<{ src: string; cap: string } | null>(null);

  const videoRef = useRef<HTMLVideoElement>(null);
  const videoVidRef = useRef<string>("");
  const progRef = useRef<HTMLDivElement>(null);
  const headRef = useRef<HTMLDivElement>(null);
  const curRef = useRef<HTMLSpanElement>(null);
  const durRef = useRef<HTMLSpanElement>(null);
  const timelineRef = useRef<HTMLDivElement>(null);
  const lightRef = useRef<HTMLDialogElement>(null);
  const lightImgRef = useRef<HTMLImageElement>(null);

  const items = (data?.items ?? []).filter((i) => i.status === "complete");
  useEffect(() => {
    if (!thVideoId && items.length) setThVideoId(items[0]?.upload_id ?? "");
  }, [items, thVideoId, setThVideoId]);
  const item = thVideoId ? data?.items.find((i) => i.upload_id === thVideoId) : undefined;

  const extractsQuery = useQuery({ queryKey: ["extracts"], queryFn: fetchExtracts });
  const allExtracts = extractsQuery.data?.thumbnails ?? [];
  const thExtracts =
    thFilter === "all" ? allExtracts : allExtracts.filter((r) => r.upload_id === thVideoId);
  const { setExtractsTotal } = dash;
  useEffect(() => {
    if (extractsQuery.data) setExtractsTotal(allExtracts.length);
  }, [extractsQuery.data, allExtracts.length, setExtractsTotal]);
  const loadThumbs = useCallback(() => {
    void queryClient.invalidateQueries({ queryKey: ["extracts"] });
  }, [queryClient]);

  const thContacts = dash.contacts ?? [];

  // Player source: set imperatively so React re-renders never reload the video.
  const { videoLink } = dash;
  useEffect(() => {
    const v = videoRef.current;
    if (!v || !thVideoId || !item) return;
    if (videoVidRef.current !== thVideoId) {
      videoVidRef.current = thVideoId;
      videoLink(item, true)
        .then((u) => {
          v.src = u;
        })
        .catch(() => v.removeAttribute("src"));
    }
  }, [thVideoId, item, videoLink]);

  useEffect(() => {
    if (light && lightRef.current) {
      const d = lightRef.current;
      try {
        if (!d.open) d.showModal();
      } catch {
        d.setAttribute("open", "");
      }
      if (lightImgRef.current) lightImgRef.current.src = light.src;
    }
  }, [light]);

  const thAddTimes = useCallback(
    (list: number[]) => {
      setThTimes((prev) => {
        const next = new Set(prev);
        for (let ts of list) {
          ts = Math.round(Math.min(Math.max(0, ts), Math.max(0, thDur - 0.1)) * 1000) / 1000;
          if (Number.isFinite(ts)) next.add(ts);
        }
        while (next.size > 100) {
          const largest = [...next].sort((a, b) => b - a)[0];
          if (largest === undefined) break;
          next.delete(largest);
        }
        return next;
      });
    },
    [thDur],
  );

  const thModeAdd = (): void => {
    if (!thDur) return;
    if (thMode === "manual") {
      thAddTimes([videoRef.current?.currentTime || 0]);
      return;
    }
    if (thMode === "interval") {
      const every = Math.max(1, parseInt(thEvery, 10) || 5);
      const out: number[] = [];
      for (let ts = every; ts <= thDur; ts += every) out.push(ts);
      thAddTimes(out);
      return;
    }
    if (thMode === "even") {
      const n = Math.max(2, Math.min(100, parseInt(thEvenN, 10) || 10));
      thAddTimes(Array.from({ length: n }, (_, i) => (thDur * (i + 0.5)) / n));
      return;
    }
    const from = thParseTime(thFrom);
    const to = thParseTime(thTo);
    if (from == null || to == null || to <= from) {
      setThErr(t("thExtractFail", { detail: "—" }));
      return;
    }
    const n = Math.max(2, Math.min(100, parseInt(thRangeN, 10) || 5));
    thAddTimes(Array.from({ length: n }, (_, i) => from + ((to - from) * (i + 0.5)) / n));
  };

  const thExtract = async (): Promise<void> => {
    if (!thVideoId || !thTimes.size) return;
    setExtracting(true);
    setThErr("");
    try {
      const r = await extractFrames(thVideoId, {
        timestamps: [...thTimes].sort((a, b) => a - b),
        format: thFmt,
        quality: thQuality || 90,
        width: thRes ? parseInt(thRes, 10) : null,
      });
      setThTimes(new Set());
      dash.showMsg(t("thExtracted", { n: String(r.thumbnails.length) }));
      loadThumbs();
    } catch (e) {
      setThErr(t("thExtractFail", { detail: errText(t)(e) }));
    } finally {
      setExtracting(false);
    }
  };

  const thDeleteIds = async (ids: string[]): Promise<void> => {
    for (const id of ids) {
      try {
        await deleteExtract(id);
      } catch {
        // keep going, like legacy
      }
      setThSel((prev) => {
        const n = new Set(prev);
        n.delete(id);
        return n;
      });
      const blob = thBlobs.get(id);
      if (blob) URL.revokeObjectURL(blob);
      thBlobs.delete(id);
    }
    loadThumbs();
  };

  const batchQuery = useQuery({
    queryKey: ["th-batch", thBatch],
    queryFn: () => fetchQueue({ limit: 500, batchId: thBatch ?? undefined }),
    enabled: !!thBatch,
    refetchInterval: (query) => {
      const jobs = query.state.data?.jobs ?? [];
      const active = jobs.some((j) => j.status === "queued" || j.status === "sending");
      return active || !query.state.data ? 2000 : false;
    },
  });
  const thBatchJobs = batchQuery.data?.jobs ?? [];
  const batchCounts = { queued: 0, sending: 0, sent: 0, failed: 0, unconfirmed: 0 };
  for (const j of thBatchJobs) {
    if (j.status in batchCounts) {
      batchCounts[j.status as keyof typeof batchCounts] += 1;
    }
  }
  const batchActive = batchCounts.queued + batchCounts.sending;
  const thProgText = batchActive
    ? t("thProg", {
        s: String(batchCounts.sent),
        f: String(batchCounts.failed + batchCounts.unconfirmed),
        q: String(batchCounts.queued),
        r: String(batchCounts.sending),
      })
    : t("thProgDone", {
        s: String(batchCounts.sent),
        f: String(batchCounts.failed + batchCounts.unconfirmed),
      });

  const thSend = async (): Promise<void> => {
    if (!thSel.size) {
      setThSendErr(t("thNoSel"));
      return;
    }
    const nums = parseNumbers(thNums).map((x) => normNum(x));
    if (!nums.length) {
      setThSendErr(t("thNoNums"));
      return;
    }
    setThSendErr("");
    setSending(true);
    const ids = thExtracts.filter((r) => thSel.has(r.id)).map((r) => r.id);
    try {
      const r = await sendWhatsAppImages({
        to: nums,
        thumbnail_ids: ids,
        caption: thCap.trim() || null,
      });
      setThBatch(r.batch_id);
      dash.showMsg(
        r.duplicates
          ? t("thQueuedDup", { n: String(r.queued), d: String(r.duplicates) })
          : t("thQueued", { n: String(r.queued) }),
      );
    } catch (e) {
      setThSendErr(errText(t)(e));
    } finally {
      setSending(false);
    }
  };

  const thRetryFailed = async (): Promise<void> => {
    const failed = thBatchJobs.filter((j) => j.status === "failed");
    for (const j of failed) {
      try {
        await retryJob(j.id);
      } catch {
        // keep going
      }
    }
    dash.showMsg(t("thRetried", { n: String(failed.length) }));
    void batchQuery.refetch();
  };

  const thCancelBatch = async (): Promise<void> => {
    if (!thBatch) return;
    try {
      await cancelWaitingJobs(thBatch);
    } catch {
      // ignore, like legacy
    }
    dash.showMsg(t("thCancelled"));
    void batchQuery.refetch();
  };

  const thDownloadZip = async (ids: string[]): Promise<void> => {
    if (!ids.length) return;
    try {
      const blob = await downloadExtractsZip(ids);
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = "thumbnails.zip";
      a.click();
      setTimeout(() => URL.revokeObjectURL(url), 5000);
    } catch (e) {
      dash.showMsg(errText(t)(e), "error");
    }
  };

  const nums = parseNumbers(thNums).map((x) => normNum(x));
  const bad = nums.filter((x) => !looksLikeNumber(x));
  const m = nums.length * thSel.size;
  const sortedTimes = [...thTimes].sort((a, b) => a - b);

  return (
    <section className="view-anim">
      <div className="th-wrap">
        <div className="th-panel">
          <h3>{t("thVideoT")}</h3>
          <p className="sub">{t("thVideoSub")}</p>
          <div className="th-pick">
            <Dropdown
              value={thVideoId || ""}
              ariaLabel="Video"
              onChange={(v) => {
                setThVideoId(v);
                setThTimes(new Set());
              }}
              options={
                items.length
                  ? items.map((i) => ({ value: i.upload_id, label: i.title || i.filename }))
                  : [{ value: "", label: t("thNoVideo") }]
              }
            />
            <span className="th-meta">
              {item
                ? t("thMeta", {
                    d: item.duration_seconds ? fmtDur(item.duration_seconds) : "—",
                    s: fmtBytes(item.size || 0),
                    r: item.width && item.height ? `${item.width}×${item.height}` : "—",
                  })
                : ""}
            </span>
          </div>
          <div className="th-gap" />
          <video
            className="th-player"
            controls
            playsInline
            preload="metadata"
            ref={videoRef}
            onLoadedMetadata={(e) => {
              setThDur(e.currentTarget.duration || thDur);
              if (durRef.current) durRef.current.textContent = fmtDur(e.currentTarget.duration || 0);
            }}
            onTimeUpdate={(e) => {
              const v = e.currentTarget;
              if (!thDur) return;
              const pct = (v.currentTime / thDur) * 100;
              if (progRef.current) progRef.current.style.width = pct + "%";
              if (headRef.current) headRef.current.style.left = pct + "%";
              if (curRef.current) curRef.current.textContent = fmtDur(v.currentTime);
              timelineRef.current?.setAttribute("aria-valuenow", String(Math.round(pct)));
            }}
          />
          <div
            className="th-timeline"
            role="slider"
            aria-label="Video timeline"
            tabIndex={0}
            aria-valuemin={0}
            aria-valuemax={100}
            aria-valuenow={0}
            ref={timelineRef}
            onClick={(e) => {
              if (!thDur) return;
              const r = e.currentTarget.getBoundingClientRect();
              if (videoRef.current) {
                videoRef.current.currentTime = Math.min(
                  thDur - 0.05,
                  Math.max(0, ((e.clientX - r.left) / r.width) * thDur),
                );
              }
            }}
            onKeyDown={(e) => {
              if (!thDur || !videoRef.current) return;
              if (e.key === "ArrowLeft") {
                videoRef.current.currentTime = Math.max(0, videoRef.current.currentTime - 1);
                e.preventDefault();
              }
              if (e.key === "ArrowRight") {
                videoRef.current.currentTime = Math.min(
                  thDur - 0.05,
                  videoRef.current.currentTime + 1,
                );
                e.preventDefault();
              }
            }}
          >
            <div className="th-prog" ref={progRef} />
            <div>
              {thDur
                ? sortedTimes.map((ts) => (
                    <span
                      key={ts}
                      className="th-mark"
                      ref={cssVar("--x", Math.min(100, (ts / thDur) * 100) + "%")}
                    />
                  ))
                : null}
            </div>
            <div className="th-head" ref={headRef} />
          </div>
          <div className="th-transport">
            <IconBtn
              icon={<StepBackIcon />}
              label={t("thBack")}
              className="btn sm"
              onClick={() => {
                if (videoRef.current) {
                  videoRef.current.currentTime = Math.max(
                    0,
                    videoRef.current.currentTime - 1 / 30,
                  );
                }
              }}
            />
            <IconBtn
              icon={<StepFwdIcon />}
              label={t("thFwd")}
              className="btn sm"
              onClick={() => {
                if (videoRef.current) {
                  videoRef.current.currentTime = Math.min(
                    thDur - 0.05,
                    videoRef.current.currentTime + 1 / 30,
                  );
                }
              }}
            />
            <span className="num">
              <span ref={curRef}>0:00</span> / <span ref={durRef}>0:00</span>
            </span>
            <span className="spacer" />
            <input
              type="text"
              className="field"
              inputMode="decimal"
              dir="ltr"
              aria-label="Timestamp in seconds"
              value={thAt}
              onChange={(e) => setThAt(e.target.value)}
              placeholder={t("thAtHint")}
            />
            <IconBtn
              icon={<PlusDashIcon />}
              label={t("thAddAt")}
              className="btn sm"
              onClick={() => {
                const ts = thParseTime(thAt);
                thAddTimes([ts == null ? videoRef.current?.currentTime || 0 : ts]);
                setThAt("");
              }}
            />
          </div>
        </div>

        <div className="th-panel">
          <h3>{t("thModeT")}</h3>
          <p className="sub">{t("thModeSub")}</p>
          <div className="th-modes">
            <div className="seg" role="group" aria-label="Extraction mode">
              <IconBtn
                icon={<CursorIcon />}
                label={t("thManual")}
                className=""
                ariaPressed={thMode === "manual"}
                onClick={() => setThMode("manual")}
              />
              <IconBtn
                icon={<ClockIcon />}
                label={t("thInterval")}
                className=""
                ariaPressed={thMode === "interval"}
                onClick={() => setThMode("interval")}
              />
              <IconBtn
                icon={<GridIcon />}
                label={t("thEven")}
                className=""
                ariaPressed={thMode === "even"}
                onClick={() => setThMode("even")}
              />
              <IconBtn
                icon={<SlidersIcon />}
                label={t("thRange")}
                className=""
                ariaPressed={thMode === "range"}
                onClick={() => setThMode("range")}
              />
            </div>
            <span className="contents">
              <input
                type="number"
                className="field"
                min="1"
                max="3600"
                step="1"
                value={thEvery}
                onChange={(e) => setThEvery(e.target.value)}
                dir="ltr"
                hidden={thMode !== "interval"}
                aria-label={t("thEveryL")}
              />
              <input
                type="number"
                className="field"
                min="2"
                max="100"
                step="1"
                value={thEvenN}
                onChange={(e) => setThEvenN(e.target.value)}
                dir="ltr"
                hidden={thMode !== "even"}
                aria-label={t("thCountL")}
              />
              <input
                type="text"
                className="field"
                inputMode="decimal"
                dir="ltr"
                hidden={thMode !== "range"}
                value={thFrom}
                onChange={(e) => setThFrom(e.target.value)}
                aria-label={t("thFromL")}
                placeholder={t("thFromL")}
              />
              <input
                type="text"
                className="field"
                inputMode="decimal"
                dir="ltr"
                hidden={thMode !== "range"}
                value={thTo}
                onChange={(e) => setThTo(e.target.value)}
                aria-label={t("thToL")}
                placeholder={t("thToL")}
              />
              <input
                type="number"
                className="field"
                min="2"
                max="100"
                step="1"
                value={thRangeN}
                onChange={(e) => setThRangeN(e.target.value)}
                dir="ltr"
                hidden={thMode !== "range"}
                aria-label={t("thRangeNL")}
              />
            </span>
            <IconBtn icon={<PlusDashIcon />} label={t("thAdd")} className="btn sm" onClick={thModeAdd} />
          </div>
          <div className="th-chips">
            {sortedTimes.map((ts) => (
              <span key={ts} className="th-chip">
                {fmtDur(ts)}
                <button
                  type="button"
                  aria-label={"Remove " + fmtDur(ts)}
                  onClick={() =>
                    setThTimes((prev) => {
                      const n = new Set(prev);
                      n.delete(ts);
                      return n;
                    })
                  }
                >
                  <span aria-hidden="true">
                    <CloseDashIcon />
                  </span>
                </button>
              </span>
            ))}
          </div>
          <p className="sub th-chips-empty" hidden={thTimes.size > 0}>
            {t("thChipsEmpty")}
          </p>
          <div className="th-extract-row">
            {extracting ? (
              <button
                className="btn primary"
                type="button"
                disabled
                title={t("thExtracting")}
                aria-label={t("thExtracting")}
              >
                <span className="spin" />
              </button>
            ) : (
              <IconBtn
                icon={<FilmIcon />}
                label={thTimes.size ? t("thExtract", { n: String(thTimes.size) }) : t("thExtract0")}
                count={thTimes.size}
                className="btn primary"
                disabled={!thVideoId || !thTimes.size}
                onClick={() => void thExtract()}
              />
            )}
            <Dropdown
              value={thFmt}
              ariaLabel="Image format"
              onChange={setThFmt}
              options={[
                { value: "jpg", label: "JPG" },
                { value: "png", label: "PNG" },
                { value: "webp", label: "WEBP" },
              ]}
            />
            <Dropdown
              value={thRes}
              ariaLabel="Resolution"
              onChange={setThRes}
              options={[
                { value: "", label: "Original" },
                { value: "1920", label: "1920px wide" },
                { value: "1280", label: "1280px wide" },
                { value: "720", label: "720px wide" },
              ]}
            />
            <label htmlFor="thQuality" className="th-meta">
              {t("thQuality")}
            </label>
            <input
              id="thQuality"
              type="range"
              min="50"
              max="100"
              value={thQuality}
              onChange={(e) => setThQuality(Number(e.target.value))}
              className="th-quality-range"
            />
            <span className="th-meta">{thQuality}</span>
          </div>
          <p className="derr" role="alert" hidden={!thErr}>
            {thErr}
          </p>
        </div>

        <div className="th-panel">
          <div className="panel-head">
            <div>
              <h3>{t("thGalT")}</h3>
              <p className="sub">{t("thGalSub")}</p>
            </div>
          </div>
          <div className="th-tools">
            <IconBtn
              icon={<CheckAllIcon />}
              label={t("thSelAll")}
              className="btn sm"
              onClick={() => setThSel(new Set(thExtracts.map((r) => r.id)))}
            />
            <IconBtn
              icon={<CheckNoneIcon />}
              label={t("thSelNone")}
              className="btn sm"
              onClick={() => setThSel(new Set())}
            />
            <IconBtn
              icon={<TrashFillIcon />}
              label={t("thDelSel")}
              className="btn sm outline-danger"
              disabled={!thSel.size}
              onClick={() => {
                void (async () => {
                  if (!thSel.size) return;
                  const ok = await dash.ask({
                    title: t("thDelSel"),
                    text: t("thConfirmDel", { n: String(thSel.size) }),
                    yes: t("del"),
                    icon: <TrashFillIcon />,
                    danger: true,
                  });
                  if (ok !== true) return;
                  const n = thSel.size;
                  await thDeleteIds([...thSel]);
                  dash.showMsg(t("thDeleted", { n: String(n) }));
                })();
              }}
            />
            <IconBtn
              icon={<StarIcon />}
              label={t("thPrimary")}
              className="btn sm"
              disabled={thSel.size !== 1}
              onClick={() => {
                void (async () => {
                  if (thSel.size !== 1 || !thVideoId) return;
                  const id = [...thSel][0] as string;
                  try {
                    await setPrimaryThumbnail(thVideoId, id);
                    dash.showMsg(t("thPrimaryDone"));
                    loadThumbs();
                    dash.refreshUploads();
                  } catch (e) {
                    dash.showMsg(
                      e instanceof ApiError && e.detail ? e.detail : errText(t)(e),
                      "error",
                    );
                  }
                })();
              }}
            />
            <span className="spacer" />
            <Dropdown
              value={thFilter}
              ariaLabel="Show frames from"
              onChange={setThFilter}
              options={[
                { value: "video", label: t("thFilterVideo") },
                { value: "all", label: t("thFilterAll") },
              ]}
            />
            <IconBtn
              icon={<DownIcon />}
              label={t("thDlSel")}
              className="btn sm"
              disabled={!thSel.size}
              onClick={() =>
                void thDownloadZip(thExtracts.filter((r) => thSel.has(r.id)).map((r) => r.id))
              }
            />
            <IconBtn
              icon={<DownIcon />}
              label={t("thDlAll")}
              className="btn sm"
              onClick={() => void thDownloadZip(thExtracts.map((r) => r.id))}
            />
          </div>
          <div className="th-gap" />
          <div className="th-grid">
            {thExtracts.map((rec) => (
              <ThTile
                key={rec.id}
                rec={rec}
                picked={thSel.has(rec.id)}
                onToggle={(id, on) =>
                  setThSel((prev) => {
                    const n = new Set(prev);
                    if (on) n.add(id);
                    else n.delete(id);
                    return n;
                  })
                }
                onDelete={(id) => void thDeleteIds([id])}
                onOpen={() => {
                  void thImgUrl(rec.id).then((u) => {
                    if (!u) return;
                    setLight({
                      src: u,
                      cap: `${rec.filename} · ${fmtDur(rec.timestamp)} · ${rec.width || "?"}×${rec.height || "?"}`,
                    });
                  });
                }}
              />
            ))}
          </div>
          <p className="empty" hidden={thExtracts.length > 0}>
            {t("thEmpty")}
          </p>
        </div>

        <div className="th-panel">
          <h3>{t("thSendT")}</h3>
          <p className="sub">{t("thSendSub")}</p>
          <div className="th-tools th-tools-mb">
            <Dropdown
              value=""
              ariaLabel="Saved recipient"
              onChange={(v) => {
                if (!v) return;
                try {
                  const c = JSON.parse(v) as { phone: string };
                  const cur = parseNumbers(thNums);
                  if (!cur.includes(c.phone)) {
                    setThNums((prev) => (prev.trim() ? prev.trim() + "\n" : "") + c.phone);
                  }
                } catch {
                  // ignore malformed option
                }
              }}
              options={[
                { value: "", label: t("thSavedHint") },
                ...thContacts.map((c) => ({
                  value: JSON.stringify(c),
                  label: c.name ? `${c.name} · ${c.phone}` : c.phone,
                })),
              ]}
            />
          </div>
          <textarea
            className="th-send-nums field"
            rows={3}
            spellCheck={false}
            autoComplete="off"
            dir="ltr"
            value={thNums}
            onChange={(e) => setThNums(e.target.value)}
            placeholder={t("thNumsHint")}
          />
          <p className={"help" + (bad.length ? " warn" : "")}>
            {bad.length
              ? t("waBad", { list: bad.slice(0, 3).map((x) => ltr(x)).join(", ") })
              : nums.length
                ? nums.length === 1
                  ? t("waNumCount1")
                  : t("waNumCount", { n: String(nums.length) })
                : ""}
          </p>
          <div className="th-gap-sm" />
          <textarea
            className="field th-cap-field"
            rows={2}
            maxLength={CAPTION_MAX}
            value={thCap}
            onChange={(e) => setThCap(e.target.value)}
            placeholder={t("thCapHint")}
          />
          <p className="help">
            <span>{thCap.length ? t("waCapCount", { n: String(thCap.length) }) : ""}</span>
          </p>
          <div className="th-extract-row">
            <IconBtn
              icon={<SendDashIcon />}
              label={thSel.size ? t("thSend", { n: String(thSel.size) }) : t("thSend0")}
              count={thSel.size}
              className="btn primary"
              disabled={sending}
              onClick={() => void thSend()}
            />
            <span className="th-meta">
              {m ? t("thSum", { v: String(thSel.size), n: String(nums.length), m: String(m) }) : ""}
            </span>
          </div>
          <p className="derr" role="alert" hidden={!thSendErr}>
            {thSendErr}
          </p>
          <div className="th-prog-box" hidden={!thBatch}>
            <p className="th-counts">{thProgText}</p>
            <div className="th-tools">
              <IconBtn
                icon={<RetryDashIcon />}
                label={t("thRetry", { n: String(batchCounts.failed) })}
                className="btn sm"
                disabled={!batchCounts.failed}
                onClick={() => void thRetryFailed()}
              />
              <IconBtn
                icon={<CloseDashIcon />}
                label={t("thCancel")}
                className="btn sm outline-danger"
                disabled={!batchActive}
                onClick={() => void thCancelBatch()}
              />
              <Link
                className="btn sm icon"
                to="/dashboard/queue"
                title={t("thViewQueue")}
                aria-label={t("thViewQueue")}
              >
                <span aria-hidden="true">
                  <ListIcon />
                </span>
              </Link>
            </div>
          </div>
        </div>

        <dialog
          className="th-light"
          ref={lightRef}
          onClose={() => setLight(null)}
        >
          <img alt="" ref={lightImgRef} />
          <p className="th-cap">{light ? light.cap : ""}</p>
          <div className="actions">
            <IconBtn
              icon={<CloseDashIcon />}
              label={t("close")}
              className="btn"
              onClick={() => {
                const d = lightRef.current;
                if (d && typeof d.close === "function") d.close();
                else setLight(null);
              }}
            />
          </div>
        </dialog>
      </div>
    </section>
  );
}
