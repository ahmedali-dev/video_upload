import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useRef, useState } from "react";
import { Link } from "react-router-dom";
import {
  ApiError,
  fetchQueue,
  pauseQueue,
  sendWhatsAppBatch,
} from "../../api/client";
import type { UploadItem } from "../../api/client";
import { useWhatsAppStatus } from "../../api/hooks";
import { useI18n } from "../../i18n/I18nContext";
import type { StringKey } from "../../i18n/strings";
import { CAPTION_MAX, captionHasVars, renderCaption } from "./caption";
import { CC_OPTIONS } from "./ContactsView";
import { useDashboard } from "./context";
import { Dropdown } from "../../components/Dropdown";
import {
  CC_FLAGS,
  MiB,
  cssVar,
  errText,
  fmtDur,
  fmtOf,
  looksLikeNumber,
  ltr,
  normNum,
  parseNumbers,
  relTime,
} from "./helpers";
import {
  AlertCircleIcon,
  ChartIcon,
  CheckDashIcon,
  CloudUploadIcon,
  CloseDashIcon,
  CsvUploadIcon,
  EyeIcon,
  IconBtn,
  InfoIcon,
  MessageIcon,
  PauseIcon,
  PlayDashIcon,
  RefreshIcon,
  RocketIcon,
  RotateCcwIcon,
  SendPlaneIcon,
  UsersIcon,
  VideoRectIcon,
} from "./icons";
import { fetchThumb, thumbUrl } from "./thumb";
import { useEffect } from "react";

// Dispatcher view, ported from the legacy DispatcherView.jsx: recipients,
// caption with {name}/{filename}/{price} templating (rendered server-side
// per job; the preview line mirrors it), send-as modes, media queue, and
// the live batch monitor with the app's one real progress bar.
function DpRow({ id, item, onRemove }: { id: string; item?: UploadItem; onRemove: () => void }) {
  const { t, fmtBytes } = useI18n();
  const [thumb, setThumb] = useState<string | null>(() => (item ? thumbUrl(item) : null));
  useEffect(() => {
    let live = true;
    if (item) {
      void fetchThumb(item).then((u) => {
        if (live) setThumb(u);
      });
    }
    return () => {
      live = false;
    };
  }, [item]);
  const name = item?.title || item?.filename || id;
  const bits: string[] = [];
  if (item?.size) bits.push(fmtBytes(item.size));
  const res: string[] = [];
  if (item?.height) res.push(item.height + "p");
  const fmt = fmtOf(item?.filename || name);
  if (fmt) res.push(fmt);
  if (item?.duration_seconds) res.push(fmtDur(item.duration_seconds));
  if (res.length) bits.push(res.join(" "));
  return (
    <div className="dp-mrow">
      <img alt={name} src={thumb || undefined} />
      <div className="dp-mmeta">
        <div className="dp-mname" dir="auto">
          {name}
        </div>
        <div className="dp-msub">
          {bits.map((b, i) => (
            <span key={i} className="dp-mtag">
              {b}
            </span>
          ))}
          {item?.status === "complete" ? (
            <span className="dp-ready">
              <CheckDashIcon />
              {t("dpReady")}
            </span>
          ) : null}
        </div>
      </div>
      <button
        type="button"
        className="dp-rm"
        aria-label={t("waRemove") + " " + name}
        onClick={onRemove}
      >
        <span aria-hidden="true">
          <CloseDashIcon />
        </span>
      </button>
    </div>
  );
}

export function DispatcherView() {
  const { t, fmtBytes } = useI18n();
  const dash = useDashboard();
  const queryClient = useQueryClient();
  const waStatus = useWhatsAppStatus().data;
  const { data, qData, waOn, dpVideos, setDpVideos } = dash;
  const contacts = dash.contacts ?? [];
  const [numsText, setNumsText] = useState("");
  const [cap, setCap] = useState("");
  const [alias, setAlias] = useState(() => {
    try {
      return localStorage.getItem("vu-alias") || "";
    } catch {
      return "";
    }
  });
  const [asVal, setAsVal] = useState("auto");
  const [dpErr, setDpErr] = useState("");
  const [dpBatch, setDpBatch] = useState<string | null>(null);
  const [dpSending, setDpSending] = useState(false);
  const csvRef = useRef<HTMLInputElement>(null);
  const capRef = useRef<HTMLTextAreaElement>(null);

  const st = waStatus;
  const workers = qData?.workers || st?.workers || 1;
  const itemsById = new Map((data?.items ?? []).map((i) => [i.upload_id, i]));

  const monitor = useQuery({
    queryKey: ["queue-monitor"],
    queryFn: () => fetchQueue({ limit: 100 }),
    refetchInterval: 2000,
  });
  const monQ = monitor.data;
  const dpPaused = !!monQ?.user_paused;

  const nums = parseNumbers(numsText).map((x) => normNum(x, dash.cc));
  const bad = nums.filter((x) => !looksLikeNumber(x));
  const good = nums.length - bad.length;
  const m = good * dpVideos.length;
  const vmax = Math.round((st?.video_max_bytes || 180 * MiB) / MiB);

  const dpSend = async (testOnly: boolean): Promise<void> => {
    const validNums = nums.filter(looksLikeNumber);
    if (!dpVideos.length) {
      setDpErr(t("dpNoMediaSend"));
      return;
    }
    if (!validNums.length) {
      setDpErr(t("waNoNums"));
      return;
    }
    const targets = testOnly ? validNums.slice(0, 1) : validNums;
    setDpSending(true);
    setDpErr("");
    try {
      const r = await sendWhatsAppBatch({
        to: targets,
        video_ids: dpVideos,
        caption: cap.trim() || null,
        as_document: asVal === "auto" ? null : asVal === "video" ? false : true,
      });
      setDpBatch(r.batch_id);
      if (testOnly) {
        dash.showMsg(t("dpTestQueued", { to: targets[0] ?? "" }), "ok", true);
      } else {
        dash.showMsg(
          r.duplicates
            ? t("waQueuedDup", { n: String(r.queued), d: String(r.duplicates) })
            : t("waQueued", { n: String(r.queued) }),
          "ok",
          true,
        );
      }
      void monitor.refetch();
      dash.refreshQueue();
    } catch (e) {
      setDpErr(
        e instanceof ApiError && e.detail
          ? t("waFail", { detail: e.detail })
          : errText(t)(e),
      );
    } finally {
      setDpSending(false);
    }
  };

  const dpClear = (): void => {
    setNumsText("");
    setCap("");
    setAlias("");
    try {
      localStorage.removeItem("vu-alias");
    } catch {
      // ignore
    }
    setAsVal("auto");
    setDpErr("");
  };

  const jobs = monQ?.jobs ?? [];
  let batchId = dpBatch;
  if (!jobs.some((j) => j.batch_id === batchId)) {
    let top: (typeof jobs)[number] | null = null;
    for (const j of jobs) {
      if (!top || (j.created_at || "") > (top.created_at || "")) top = j;
    }
    batchId = top ? top.batch_id : null;
  }
  const batch = jobs.filter((j) => j.batch_id === batchId);
  const bySuffix = new Map(contacts.map((c) => [c.phone.slice(-4), c]));
  const recent = [...jobs]
    .sort((a, b) => (b.created_at || "").localeCompare(a.created_at || ""))
    .slice(0, 3);

  const addOptions = (data?.items ?? []).filter(
    (it) => !dpVideos.includes(it.upload_id) && it.status === "complete",
  );
  let totalSize = 0;
  let known = 0;
  for (const id of dpVideos) {
    const it = itemsById.get(id);
    if (it?.size) {
      totalSize += it.size;
      known++;
    }
  }

  // Caption preview: what the first recipient will actually get (the
  // server renders the template per job; renderCaption mirrors it).
  const firstValid = nums.find(looksLikeNumber);
  const firstItem = dpVideos.length ? itemsById.get(dpVideos[0] as string) : undefined;
  const previewName = firstValid
    ? contacts.find((c) => c.phone === firstValid.replace("+", ""))?.name ?? null
    : null;
  const capPreview =
    captionHasVars(cap) && dpVideos.length
      ? renderCaption(cap, { name: previewName, filename: firstItem?.filename ?? "" })
      : null;

  const asSeg = (value: string, titleKey: StringKey, subKey: StringKey, star: boolean) => (
    <label>
      <input
        type="radio"
        name="dpAs"
        value={value}
        checked={asVal === value}
        onChange={() => setAsVal(value)}
      />
      <span className="dp-seg-in">
        <b>
          <span>{t(titleKey)}</span>
          {star ? <span aria-hidden="true">✦</span> : null}
        </b>
        <span>{t(subKey)}</span>
      </span>
    </label>
  );

  const batchDone = batch.filter((j) =>
    ["sent", "failed", "unconfirmed", "cancelled"].includes(j.status),
  ).length;
  const batchSent = batch.filter((j) => j.status === "sent").length;
  const batchErrs = batch.filter(
    (j) => j.status === "failed" || j.status === "unconfirmed",
  ).length;
  const batchPct = batch.length ? Math.round((batchDone / batch.length) * 100) : 0;
  const batchFirst = batch[0] ? itemsById.get(batch[0].upload_id) : undefined;

  return (
    <section className="dp-view view-anim" aria-labelledby="dashTitle">
      <div className="dp-sheet">
        <div className="dp-hero">
          <span className="dp-ico" aria-hidden="true">
            <SendPlaneIcon />
          </span>
          <div className="minw0">
            <h2>
              <span>{t("dpHeroT")}</span>{" "}
              <span className={"dp-live" + (!(waOn && st?.connected) ? " off" : "")}>
                <span className="dot" />
                <span>{waOn && st?.connected ? t("dpLive") : t("dpNotLive")}</span>
              </span>
            </h2>
            <p>{t("dpHeroSub")}</p>
          </div>
          <div className="dp-chips">
            <span className="dp-chip">
              {st?.backend
                ? t("dpBackend", { b: st.backend === "waha" ? "WAHA" : "Neonize" })
                : t("dpBackendOff")}
            </span>
            <span className="dp-chip">{t("dpWorkers", { n: String(workers) })}</span>
          </div>
        </div>
        <div className="dp-banner">
          <InfoIcon />
          <div className="minw0 flex1">
            <b>{t("dpBannerT")}</b>
            <p>{t("dpBannerP")}</p>
          </div>
          <div className="dp-chips">
            <span className="dp-chip dp-mono">{t("dpThreads", { n: String(workers) })}</span>
            <span className="dp-chip dp-mono">{t("dpDurable")}</span>
          </div>
        </div>
        <div className="dp-grid">
          <div className="dp-col">
            <div className="dp-panel">
              <div className="dp-panel-head">
                <UsersIcon />
                <h3>{t("dpRecT")}</h3>
                <span className="dp-pill">{t("dpRecPill")}</span>
              </div>
              <div className="dp-row2">
                <div>
                  <label className="dp-lab">{t("dpContactL")}</label>
                  <Dropdown
                    value=""
                    ariaLabel="Contact Group Preset"
                    className="dd-block"
                    onChange={(v) => {
                      if (!v) return;
                      try {
                        const c = JSON.parse(v) as { phone: string };
                        const cur = parseNumbers(numsText);
                        if (!cur.includes(c.phone)) {
                          setNumsText((prev) => (prev.trim() ? prev.trim() + "\n" : "") + c.phone);
                        }
                      } catch {
                        // ignore malformed option
                      }
                    }}
                    options={[
                      { value: "", label: t("dpSavedHint") },
                      ...contacts.map((c) => ({
                        value: JSON.stringify(c),
                        label: c.name ? `${c.name} · ${c.phone}` : c.phone,
                      })),
                    ]}
                  />
                </div>
                <div>
                  <label className="dp-lab" htmlFor="dpAlias">
                    {t("dpAliasL")}
                  </label>
                  <input
                    id="dpAlias"
                    type="text"
                    maxLength={60}
                    className="dp-field"
                    autoComplete="off"
                    value={alias}
                    placeholder={t("dpAliasHint")}
                    onChange={(e) => {
                      setAlias(e.target.value);
                      try {
                        localStorage.setItem("vu-alias", e.target.value);
                      } catch {
                        // ignore
                      }
                    }}
                  />
                </div>
              </div>
              <div>
                <div className="dp-nums-head">
                  <label className="dp-lab dp-lab-m0" htmlFor="dpNums">
                    {t("dpNumsL")}
                  </label>
                  <span className={"dp-valid" + (!good ? " none" : "")}>
                    {good
                      ? good === 1
                        ? t("waNumCount1")
                        : t("waNumCount", { n: String(good) })
                      : t("dpNoNums")}
                  </span>
                </div>
                <div className="dp-cc-row mt6">
                  <div className="dp-cc">
                    <span aria-hidden="true">{CC_FLAGS[dash.cc] || ""}</span>
                    <Dropdown
                      value={dash.cc}
                      onChange={dash.setCc}
                      options={CC_OPTIONS.map((o) =>
                        o.value === "+1" ? { ...o, label: "USA / Canada (+1)" } : o,
                      )}
                    />
                  </div>
                  <textarea
                    id="dpNums"
                    rows={4}
                    className="dp-field field-flex"
                    spellCheck={false}
                    autoComplete="off"
                    dir="ltr"
                    value={numsText}
                    onChange={(e) => setNumsText(e.target.value)}
                    placeholder={t("waNumsHint")}
                  />
                </div>
                <div className="dp-note mt6">
                  <span>{t("dpNormNote")}</span>
                  <button
                    className="dp-link"
                    type="button"
                    title={t("dpCsv")}
                    aria-label={t("dpCsv")}
                    onClick={() => csvRef.current?.click()}
                  >
                    <CsvUploadIcon />
                  </button>
                  <input
                    type="file"
                    accept=".csv,.txt,text/csv,text/plain"
                    hidden
                    ref={csvRef}
                    onChange={(e) => {
                      void (async () => {
                        const f = e.target.files?.[0];
                        if (!f) return;
                        const text = await f.text();
                        const found = parseNumbers(text)
                          .map((x) => normNum(x, dash.cc))
                          .filter(looksLikeNumber);
                        const cur = new Set(nums);
                        const add = found.filter((x) => !cur.has(x));
                        if (add.length) {
                          setNumsText(
                            (prev) => (prev.trim() ? prev.trim() + "\n" : "") + add.join("\n"),
                          );
                        }
                        dash.showMsg(
                          t("dpCsvAdded", { n: String(add.length) }),
                          add.length ? "ok" : "error",
                        );
                        e.target.value = "";
                      })();
                    }}
                  />
                </div>
                <p className={"help help-mt6" + (bad.length ? " warn" : "")}>
                  {bad.length
                    ? t("waBad", { list: bad.slice(0, 3).map((x) => ltr(x)).join(", ") })
                    : ""}
                </p>
              </div>
            </div>
            <div className="dp-panel">
              <div className="dp-panel-head">
                <MessageIcon />
                <h3>{t("dpCapT")}</h3>
                <span className="dp-pill dp-var-pill">
                  {["{name}", "{filename}", "{price}"].map((v) => (
                    <button
                      key={v}
                      className="dp-var"
                      type="button"
                      data-var={v}
                      onClick={() => {
                        const ta = capRef.current;
                        if (!ta) return;
                        const s = ta.selectionStart;
                        const e2 = ta.selectionEnd;
                        setCap(cap.slice(0, s) + v + cap.slice(e2));
                        requestAnimationFrame(() => {
                          ta.focus();
                          ta.selectionStart = ta.selectionEnd = s + v.length;
                        });
                      }}
                    >
                      {v}
                    </button>
                  ))}
                </span>
              </div>
              <div>
                <textarea
                  id="dpCap"
                  rows={4}
                  maxLength={CAPTION_MAX}
                  className="dp-field"
                  ref={capRef}
                  value={cap}
                  onChange={(e) => setCap(e.target.value)}
                  placeholder={t("dpCapHint")}
                />
                <div className="dp-note mt6">
                  <span>
                    {t("dpCapHint2", { name: "{name}", filename: "{filename}", price: "{price}" })}
                  </span>
                  <span className="dp-mono">{t("waCapCount", { n: String(cap.length) })}</span>
                </div>
                {capPreview !== null ? (
                  <p className="help dp-cap-preview">
                    {t("dpCapPreview", { text: capPreview })}
                  </p>
                ) : null}
              </div>
              <div>
                <span className="dp-lab">{t("dpAsL")}</span>
                <div className="dp-seg" role="radiogroup" aria-label={t("dpAsL")}>
                  {asSeg("auto", "dpAsAuto", "dpAsAutoSub", true)}
                  {asSeg("video", "dpAsVideo", "dpAsVideoSub", false)}
                  {asSeg("document", "dpAsDoc", "dpAsDocSub", false)}
                </div>
                <p className="help help-mt6">
                  {t(("waAsHelp_" + asVal) as StringKey, { mb: String(vmax) })}
                </p>
              </div>
            </div>
            <div className="dp-actions">
              <button
                className="dp-btn"
                type="button"
                title={t("dpClear")}
                aria-label={t("dpClear")}
                onClick={dpClear}
              >
                <RotateCcwIcon />
              </button>
              <button
                className="dp-btn"
                type="button"
                title={t("dpTest")}
                aria-label={t("dpTest")}
                disabled={dpSending}
                onClick={() => void dpSend(true)}
              >
                <EyeIcon />
              </button>
              <button
                className="dp-btn primary"
                type="button"
                title={t("dpSend")}
                aria-label={t("dpSend")}
                disabled={!(good && dpVideos.length) || dpSending}
                onClick={() => void dpSend(false)}
              >
                <RocketIcon />
              </button>
              <p className="derr dp-err" role="alert" hidden={!dpErr}>
                {dpErr}
              </p>
              <div className="dp-note dp-sum" hidden={!m}>
                {m
                  ? t(dpVideos.length === 1 ? "waSumLine1" : "waSumLine", {
                      v: String(dpVideos.length),
                      n: String(good),
                      m: String(m),
                    })
                  : ""}
              </div>
            </div>
          </div>
          <div className="dp-col">
            <div className="dp-panel">
              <div className="dp-panel-head">
                <VideoRectIcon />
                <h3>{t("dpMediaT")}</h3>
                <span className="dp-pill dp-mono">
                  {dpVideos.length ? t("dpClips", { n: String(dpVideos.length) }) : ""}
                </span>
              </div>
              <div className="dp-stats">
                <div>
                  <span className="lbl">{t("dpStatFiles")}</span>
                  <span className="big">{dpVideos.length}</span>
                </div>
                <div>
                  <span className="lbl">{t("dpStatSize")}</span>
                  <span className="big teal">{known ? fmtBytes(totalSize) : "–"}</span>
                </div>
                <div>
                  <span className="lbl">{t("dpStatRecv")}</span>
                  <span className="big green">{good}</span>
                </div>
              </div>
              <div className="dp-media">
                {dpVideos.map((id) => (
                  <DpRow
                    key={id}
                    id={id}
                    item={itemsById.get(id)}
                    onRemove={() => setDpVideos(dpVideos.filter((x) => x !== id))}
                  />
                ))}
                {!dpVideos.length ? <div className="dp-empty">{t("dpNoMedia")}</div> : null}
              </div>
              <div>
                <label className="dp-lab">{t("dpAddL")}</label>
                <Dropdown
                  value=""
                  ariaLabel="Add video"
                  className="dd-block"
                  onChange={(v) => {
                    if (!v) return;
                    setDpVideos([...new Set([...dpVideos, v])]);
                  }}
                  options={[
                    { value: "", label: t("dpAddHint") },
                    ...addOptions.map((it) => ({
                      value: it.upload_id,
                      label: it.title || it.filename,
                    })),
                  ]}
                />
              </div>
              <Link className="dp-drop" to="/upload">
                <span className="dp-ico">
                  <CloudUploadIcon />
                </span>
                <b>{t("dpDropT")}</b>
                <span>{t("dpDropSub")}</span>
              </Link>
            </div>
            <div className="dp-panel">
              <div className="dp-panel-head">
                <ChartIcon />
                <h3>{t("dpMonT")}</h3>
                <span className="dp-pill">
                  {batch.length &&
                  batch.some((j) => j.status === "sending" || j.status === "queued")
                    ? t("dpTransmitting")
                    : t("dpIdle")}
                </span>
              </div>
              <div className="dp-mon-card" hidden={!batch.length}>
                {batch.length ? (
                  <>
                    <div className="dp-mon-head">
                      <span className="dp-batch">
                        {"#" + (batchId || "").slice(0, 6).toUpperCase()}
                      </span>
                      <div className="minw0">
                        <b>
                          {batch.length === 1
                            ? t("dpBatchT1")
                            : t("dpBatchT", { n: String(batch.length) })}
                        </b>
                        <small>
                          {alias ||
                            (batchFirst
                              ? t("dpDelivering", {
                                  name: batchFirst.title || batchFirst.filename,
                                })
                              : "")}
                        </small>
                      </div>
                      <span className="dp-pct">{batchPct + "%"}</span>
                    </div>
                    <div className="dp-prog">
                      <i ref={cssVar("--w", batchPct + "%")} />
                    </div>
                    <div className="dp-mon-stats">
                      <span>
                        {t("dpDispatched", {
                          s: String(batchSent),
                          n: String(batch.length),
                        })}
                      </span>
                      <span>
                        {batchErrs ? t("dpErrors", { n: String(batchErrs) }) : t("dpNoErrors")}
                      </span>
                    </div>
                  </>
                ) : null}
              </div>
              <div className="dp-empty" hidden={batch.length > 0}>
                {t("dpNoBatch")}
              </div>
              <div>
                <span className="dp-lab">{t("dpEventsL")}</span>
                <div className="dp-events">
                  {recent.map((j) => {
                    const c = bySuffix.get(String(j.to || "").replace(/^…/, ""));
                    return (
                      <div className="dp-ev" key={j.id}>
                        <span
                          className={
                            j.status === "sent"
                              ? "ok"
                              : j.status === "sending"
                                ? "run"
                                : j.status === "failed" || j.status === "unconfirmed"
                                  ? "bad"
                                  : "mut"
                          }
                        >
                          {j.status === "sent" ? (
                            <CheckDashIcon />
                          ) : j.status === "sending" ? (
                            <RefreshIcon />
                          ) : (
                            <AlertCircleIcon />
                          )}
                        </span>
                        <span className="num" dir="ltr">
                          {c ? "+" + c.phone : j.to || ""}
                        </span>
                        <span className="nm">{c?.name ? "• (" + c.name + ")" : ""}</span>
                        <time>
                          {t("dpWhen", { when: relTime(j.finished_at || j.created_at) })}
                        </time>
                      </div>
                    );
                  })}
                  {!recent.length ? <div className="dp-empty">{t("dpNoEvents")}</div> : null}
                </div>
              </div>
              <div className="dp-mon-foot">
                <IconBtn
                  icon={dpPaused ? <PlayDashIcon /> : <PauseIcon />}
                  label={dpPaused ? t("qResume") : t("qPause")}
                  className="dp-link"
                  onClick={() => {
                    void (async () => {
                      try {
                        await pauseQueue(!dpPaused);
                        void monitor.refetch();
                        void queryClient.invalidateQueries({ queryKey: ["queue"] });
                      } catch (e) {
                        dash.showMsg(errText(t)(e), "error");
                      }
                    })();
                  }}
                />
                <Link className="dp-link" to="/dashboard/queue">
                  <span>{t("dpLogs")}</span>
                  <span aria-hidden="true">&rarr;</span>
                </Link>
              </div>
            </div>
          </div>
        </div>
      </div>
    </section>
  );
}
