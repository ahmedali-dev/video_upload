import { useEffect, useRef } from "react";
import { useWhatsAppStatus } from "../../api/hooks";
import { useI18n } from "../../i18n/I18nContext";
import { stateLabel } from "../../i18n/strings";
import type { StringKey } from "../../i18n/strings";
import { useDashboard } from "./context";
import { iso, jobStatus, ltr, progressLabel, timelineText } from "./helpers";
import {
  ArrowUpRightIcon,
  CloseDashIcon,
  IconBtn,
  OctagonIcon,
  PauseIcon,
  PlayDashIcon,
  RefreshIcon,
  RetryDashIcon,
  TextBtn,
} from "./icons";
import { JobTimeline } from "./JobTimeline";
import { Skel, SkelStat, Stat } from "./Stat";

// Queue view, ported from the legacy QueueView.jsx, plus the per-stage
// JobTimeline under each job's progress (server timeline since v32;
// timings fallback for older jobs).
function qLogsTime(ts: string, lang: string): string {
  try {
    return new Date(ts).toLocaleTimeString(lang === "ar" ? "ar" : "en-GB", { hour12: false });
  } catch {
    return String(ts || "").slice(11, 19);
  }
}

export function QueueView() {
  const { t, lang, fmtBytes } = useI18n();
  const dash = useDashboard();
  const { qData, data, qStatus, setQStatus, qLimit, setQLimit, logs } = dash;
  const waStatus = useWhatsAppStatus().data;
  const logBoxRef = useRef<HTMLDivElement>(null);
  const sizeOf = (id: string): number | null =>
    data?.items.find((i) => i.upload_id === id)?.size ?? null;

  useEffect(() => {
    const box = logBoxRef.current;
    if (box && logs.follow) box.scrollTop = box.scrollHeight;
  }, [logs.lines, logs.follow]);

  if (!qData) {
    const skelRow = (cols: Array<[string, string]>, key: number) => (
      <tr key={key} aria-hidden="true">
        {cols.map(([label, w], i) => (
          <td key={i} data-label={label || undefined}>
            <Skel w={w} h={12} />
          </td>
        ))}
      </tr>
    );
    return (
      <section className="view-anim">
        <div className="settings">
          <div className="panel" aria-labelledby="pConnT">
            <h2 id="pConnT">{t("pConn")}</h2>
            <div />
          </div>
          <div className="panel" aria-labelledby="pLimT">
            <h2 id="pLimT">{t("pLim")}</h2>
            <dl className="kv" />
            <p className="foot" />
          </div>
        </div>
        <div className="stat-grid q-stat-grid">
          {Array.from({ length: 4 }, (_, i) => (
            <SkelStat key={i} />
          ))}
        </div>
        <div className="panel panel-mb">
          <div className="panel-head">
            <div>
              <h2>{t("qLoad")}</h2>
            </div>
            <span className="sub2" />
          </div>
          <div className="worker-chips">
            {Array.from({ length: 3 }, (_, i) => (
              <Skel key={i} className="skel-chip" w="150px" h={34} />
            ))}
          </div>
        </div>
        <div className="qtable-wrap">
          <table className="qtable">
            <thead>
              <tr>
                <th>{t("qColJob")}</th>
                <th>{t("qColVideo")}</th>
                <th>{t("qColTo")}</th>
                <th>{t("qColStatus")}</th>
                <th>{t("qColWorker")}</th>
                <th>{t("qColProg")}</th>
                <th>{t("qColTime")}</th>
                <th />
              </tr>
            </thead>
            <tbody>
              {Array.from({ length: 5 }, (_, i) =>
                skelRow(
                  [
                    [t("qColJob"), "34px"],
                    [t("qColVideo"), "46%"],
                    [t("qColTo"), "70px"],
                    [t("qColStatus"), "84px"],
                    [t("qColWorker"), "60px"],
                    [t("qColProg"), "150px"],
                    [t("qColTime"), "90px"],
                  ],
                  i,
                ),
              )}
            </tbody>
          </table>
        </div>
      </section>
    );
  }

  const c = qData.counts;
  const queued = c["queued"] ?? 0;
  const sending = c["sending"] ?? 0;
  const sent = c["sent"] ?? 0;
  const failed = c["failed"] ?? 0;
  const unconfirmed = c["unconfirmed"] ?? 0;
  const workers = qData.workers || 1;
  const rank = (s: string): number => (s === "sending" ? 0 : s === "queued" ? 1 : 2);
  const sorted = [...qData.jobs].sort(
    (a, b) => rank(a.status) - rank(b.status) || (a.status === "queued" ? a.id - b.id : b.id - a.id),
  );
  const sendingJobs = sorted.filter((j) => j.status === "sending");
  const errRate = sent + failed ? Math.round((failed / (sent + failed)) * 100) : 0;
  const total = qStatus
    ? (c[qStatus] ?? 0)
    : Object.values(c).reduce((x, y) => x + y, 0);
  const tabs: Array<[string, StringKey, number]> = [
    ["", "qTabAll", total],
    ["sending", "qTabActive", sending],
    ["queued", "qTabWaiting", queued],
    ["failed", "qTabFailed", failed],
    ["unconfirmed", "qTabCheck", unconfirmed],
    ["sent", "qTabHistory", sent],
  ];
  const st = waStatus;
  const mb = (b: number | undefined): string => ltr(Math.round((b ?? 0) / 1048576) + " MB");
  const linkMissing = st && st.backend === "waha" && !st.public_url;

  return (
    <section className="view-anim">
      <div className="settings">
        <div className="panel" aria-labelledby="pConnT">
          <h2 id="pConnT">{t("pConn")}</h2>
          <div>
            {st ? (
              <>
                <div className="status-line">
                  <span className={"dot " + (st.connected ? "ok" : "bad")} />
                  <span>
                    {st.connected
                      ? t("pill_connected")
                      : t("pill_other", { state: stateLabel(t, st.state) })}
                  </span>
                </div>
                <dl className="kv">
                  <dt>{t("account")}</dt>
                  <dd>{st.account ? ltr(st.account) : "—"}</dd>
                  <dt>{t("linkedVia")}</dt>
                  <dd>
                    {st.backend === "waha"
                      ? "WAHA"
                      : st.backend === "neonize"
                        ? "Neonize"
                        : String(st.backend || "—")}
                  </dd>
                  {st.error ? (
                    <>
                      <dt>{t("lastError")}</dt>
                      <dd className="bad wrap">{st.error}</dd>
                    </>
                  ) : null}
                </dl>
                {!st.connected ? <p className="foot">{t("connHint")}</p> : null}
              </>
            ) : null}
          </div>
        </div>
        <div className="panel" aria-labelledby="pLimT">
          <h2 id="pLimT">{t("pLim")}</h2>
          {st ? (
            <>
              <dl className="kv">
                <dt>
                  {t("rWorkers")}
                  <small>VIDEO_UPLOAD_WHATSAPP_WORKERS</small>
                </dt>
                <dd>{String(st.workers ?? 1)}</dd>
                <dt>
                  {t("rSameNumber")}
                  <small>VIDEO_UPLOAD_WHATSAPP_PARALLEL_SAME_NUMBER</small>
                </dt>
                <dd>{t(st.parallel_same_number ? "vParallel" : "vOrder")}</dd>
                <dt>
                  {t("rVideo")}
                  <small>VIDEO_UPLOAD_WHATSAPP_VIDEO_MAX_MB</small>
                </dt>
                <dd>{mb(st.video_max_bytes)}</dd>
                <dt>
                  {t("rDoc")}
                  <small>VIDEO_UPLOAD_WHATSAPP_MAX_MB</small>
                </dt>
                <dd>{mb(st.max_bytes)}</dd>
                <dt>
                  {t("rDelay")}
                  <small>VIDEO_UPLOAD_WHATSAPP_QUEUE_DELAY</small>
                </dt>
                <dd>{t("sec", { n: ltr(String(st.queue_delay_seconds ?? "")) })}</dd>
                <dt>
                  {t("rConvert")}
                  <small>VIDEO_UPLOAD_WHATSAPP_CONVERT</small>
                </dt>
                <dd>{st.convert ? t("on") : t("off")}</dd>
                {st.backend === "waha" ? (
                  <>
                    <dt>
                      {t("rLink")}
                      <small>VIDEO_UPLOAD_PUBLIC_URL</small>
                    </dt>
                    <dd className={st.public_url ? "good" : "bad"}>
                      {st.public_url ? t("linkSet") : t("linkMissing")}
                    </dd>
                  </>
                ) : null}
              </dl>
              <p className="foot">{t("limFoot") + (linkMissing ? " " + t("linkWarn") : "")}</p>
            </>
          ) : (
            <>
              <dl className="kv" />
              <p className="foot" />
            </>
          )}
        </div>
      </div>
      <div className="stat-grid q-stat-grid">
        <Stat
          lbl={t("qStatWorkers")}
          big={String(workers)}
          sub={
            t("qMaxActive") +
            " · " +
            t("qPoolAlloc") +
            " " +
            Math.round((workers / 10) * 100) +
            "% " +
            t("qCapacity")
          }
          meter={workers / 10}
        />
        <Stat lbl={t("qStatActive")} big={String(sending)} sub={t("qInFlight")} cls="green" />
        <Stat lbl={t("qStatWaiting")} big={String(queued)} sub={t("qJobsSched")} />
        <Stat
          lbl={t("qStatOut")}
          big={String(sent)}
          sub={t("qDelivered") + " · " + failed + " " + t("qErrors") + " (" + errRate + "%)"}
          meter={sent + failed ? sent / (sent + failed) : 0}
        />
      </div>
      <div className="panel panel-mb">
        <div className="panel-head">
          <div>
            <h2>{t("qLoad")}</h2>
          </div>
          <span className="sub2" />
        </div>
        <div className="worker-chips">
          {Array.from({ length: workers }, (_, i) => {
            const j =
              sendingJobs.find((x) => x.worker === i + 1) ||
              (!sendingJobs.some((x) => x.worker) ? sendingJobs[i] : undefined);
            if (!j) {
              return (
                <div className="wchip idle" key={i}>
                  <div className="wname">{"Worker #" + (i + 1)}</div>
                  <div className="wjob">{t("qWorkerStandby")}</div>
                </div>
              );
            }
            return (
              <div className="wchip busy" key={i}>
                <div className="wname">
                  <span>{"Worker #" + (i + 1)}</span>
                  <span className="spin" aria-hidden="true" />
                </div>
                <div className="wjob">{iso(j.filename || j.upload_id)}</div>
              </div>
            );
          })}
        </div>
      </div>
      <div className="qtools">
        <span>
          <IconBtn
            icon={qData.user_paused ? <PlayDashIcon /> : <PauseIcon />}
            label={qData.user_paused ? t("qResumeAll") : t("qPauseAll")}
            className="btn sm"
            onClick={dash.togglePause}
          />
        </span>
        <span hidden={!failed}>
          <IconBtn
            icon={<RetryDashIcon />}
            label={t("qRetryFailed", { n: String(failed) })}
            count={failed}
            className="btn sm"
            onClick={dash.retryFailed}
          />
        </span>
        <span className="spacer" />
        <span hidden={!queued}>
          <IconBtn
            icon={<OctagonIcon />}
            label={t("qEmergency")}
            className="btn sm outline-danger"
            onClick={dash.cancelAll}
          />
        </span>
        <IconBtn
          icon={<RefreshIcon />}
          label={t("refresh")}
          className="btn sm"
          onClick={dash.refreshQueue}
        />
      </div>
      <div className="qtabs" role="tablist">
        {tabs.map(([k, label, n]) => (
          <button
            key={k || "all"}
            type="button"
            className={"qtab" + (qStatus === k ? " on" : "")}
            role="tab"
            aria-selected={qStatus === k}
            onClick={() => setQStatus(qStatus === k ? "" : k)}
          >
            <span>{t(label)}</span>
            <b>{String(n)}</b>
          </button>
        ))}
      </div>
      <p className="qnote" hidden={!(qData.user_paused || qData.paused)}>
        {qData.user_paused
          ? t("qPausedUser")
          : qData.paused
            ? t("qPaused", { state: stateLabel(t, qData.whatsapp) })
            : ""}
      </p>
      <div className="qtable-wrap">
        <table className="qtable">
          <thead>
            <tr>
              <th>{t("qColJob")}</th>
              <th>{t("qColVideo")}</th>
              <th>{t("qColTo")}</th>
              <th>{t("qColStatus")}</th>
              <th>{t("qColWorker")}</th>
              <th>{t("qColProg")}</th>
              <th>{t("qColTime")}</th>
              <th />
            </tr>
          </thead>
          <tbody>
            {sorted.map((j) => {
              const sz = sizeOf(j.upload_id);
              return (
                <tr key={j.id} className={j.status === "failed" ? "failed-row" : undefined}>
                  <td className="jid" data-label={t("qColJob")}>
                    {"#" + j.id}
                  </td>
                  <td data-label={t("qColVideo")}>
                    <div className="fwrap">
                      <div className="fname">{iso(j.filename || j.upload_id)}</div>
                      <div className="fmeta">
                        {(sz != null ? fmtBytes(sz) : "") +
                          (j.sent_as
                            ? " · " + t(j.sent_as === "document" ? "qModeDoc" : "qModeVideo")
                            : "")}
                      </div>
                    </div>
                  </td>
                  <td className="to" data-label={t("qColTo")}>
                    {ltr(j.to)}
                  </td>
                  <td data-label={t("qColStatus")}>
                    <span className={"badge " + j.status}>{jobStatus(t, j)}</span>
                  </td>
                  <td data-label={t("qColWorker")}>{j.worker ? "Worker " + j.worker : "—"}</td>
                  <td className="prog" data-label={t("qColProg")}>
                    {j.status === "sending" ? (
                      <div className="prog">
                        <span className="spin" aria-hidden="true" />
                        <small>{progressLabel(t, fmtBytes, j.progress)}</small>
                      </div>
                    ) : j.status === "queued" ? (
                      <small>
                        {j.position === 1
                          ? t("qNextInQueue")
                          : t("j_queued", { pos: String(j.position || "") }).trim()}
                      </small>
                    ) : j.status === "sent" ? (
                      <small>
                        {t("j_sent") +
                          (j.sent_as
                            ? " · " +
                              t("sentAs", { kind: t(("kind_" + j.sent_as) as StringKey) })
                            : "") +
                          (j.note ? " · " + j.note : "")}
                      </small>
                    ) : j.status === "failed" && j.error ? (
                      <small className="err">{j.error}</small>
                    ) : j.status === "unconfirmed" ? (
                      <small>{j.note || t("j_unconfirmed")}</small>
                    ) : (
                      <small>{j.note || ""}</small>
                    )}
                    <JobTimeline job={j} t={t} />
                  </td>
                  <td className="tl" data-label={t("qColTime")}>
                    {timelineText(t, j)}
                  </td>
                  <td>
                    {j.status === "queued" ? (
                      <TextBtn
                        icon={<CloseDashIcon />}
                        label={t("jCancel")}
                        className="btn sm outline-danger"
                        onClick={() => dash.jobAction(j, "cancel")}
                      />
                    ) : null}
                    {["failed", "unconfirmed", "cancelled"].includes(j.status) ? (
                      <TextBtn
                        icon={<RetryDashIcon />}
                        label={t("jRetry")}
                        className="btn sm"
                        onClick={() => dash.jobAction(j, "retry")}
                      />
                    ) : null}
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
      <p className="empty" hidden={qData.jobs.length > 0}>
        {qStatus ? t("qNone") : t("qEmpty")}
      </p>
      <div className="more" hidden={!(qData.jobs.length < total && qData.jobs.length >= qLimit)}>
        <button className="btn" type="button" onClick={() => setQLimit(qLimit + 40)}>
          {t("qMore")}
        </button>
      </div>
      <div className="banner">
        <span className="ico">
          <ArrowUpRightIcon />
        </span>
        <div>
          <h3>
            {t("qSameTitle")}
            <span className={qData.parallel_same_number ? "tag-on" : "tag-off"}>
              {qData.parallel_same_number ? "ACTIVE" : "OFF"}
            </span>
          </h3>
          <p>{t(qData.parallel_same_number ? "qSameOn" : "qSameOff")}</p>
        </div>
      </div>
      <div className="panel panel-mt">
        <div className="panel-head">
          <div>
            <h2>{t("qLogsT")}</h2>
            <p>{t("qLogsSub")}</p>
          </div>
          <span className={"sub2" + (logs.live ? " live" : "")}>
            {logs.live ? "● " + t("qLogsLive") : t("qLogsPolling")}
          </span>
        </div>
        <div className="log-tools">
          <div className="qtabs" role="tablist">
            <button
              type="button"
              className={"qtab" + (logs.scope === "whatsapp" ? " on" : "")}
              onClick={() => dash.setLogScope("whatsapp")}
            >
              {t("qLogsWa")}
            </button>
            <button
              type="button"
              className={"qtab" + (logs.scope === "all" ? " on" : "")}
              onClick={() => dash.setLogScope("all")}
            >
              {t("qLogsAll")}
            </button>
          </div>
          <select
            aria-label="level"
            value={logs.level}
            onChange={(e) => dash.setLogLevel(e.target.value)}
          >
            <option value="">{t("qLogsLvAll")}</option>
            <option value="INFO">{t("qLogsLvInfo")}</option>
            <option value="WARNING">{t("qLogsLvWarn")}</option>
            <option value="ERROR">{t("qLogsLvErr")}</option>
          </select>
          <button
            className={"btn sm log-follow" + (logs.follow ? " on" : "")}
            type="button"
            aria-pressed={logs.follow}
            onClick={() => dash.setLogFollow(!logs.follow)}
          >
            {t("qLogsFollow")}
          </button>
        </div>
        <div
          className="log-lines"
          tabIndex={0}
          ref={logBoxRef}
          onScroll={(e) => {
            const box = e.currentTarget;
            if (logs.follow && box.scrollTop + box.clientHeight < box.scrollHeight - 8) {
              dash.setLogFollow(false);
            }
          }}
        >
          {logs.lines.map((e, i) => (
            <div className="log-line" key={i}>
              <span className="lt">{qLogsTime(e.ts, lang) + " "}</span>
              <span className={"ll " + e.level}>{e.level + " "}</span>
              <span>{e.message}</span>
            </div>
          ))}
        </div>
        <p className="empty" hidden={logs.lines.length > 0}>
          {t("qLogsEmpty")}
        </p>
      </div>
    </section>
  );
}
