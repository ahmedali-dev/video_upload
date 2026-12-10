import type { ReactNode } from "react";
import { useWhatsAppStatus } from "../../api/hooks";
import { useI18n } from "../../i18n/I18nContext";
import { stateLabel } from "../../i18n/strings";
import { useDashboard } from "./context";
import { iso, jobStatus, ltr, progressLabel } from "./helpers";
import { GridIcon, LinkIcon, PhoneIcon, RetryDashIcon, TextBtn, WifiIcon } from "./icons";
import { Skel, SkelStat, Stat } from "./Stat";

// Overview view, ported from the legacy OverviewView.jsx.
export function OverviewView() {
  const { t, fmtBytes } = useI18n();
  const { data, qData, waOn, retryFailed } = useDashboard();
  const waStatus = useWhatsAppStatus().data;
  const sizeOf = (id: string): number | null =>
    data?.items.find((i) => i.upload_id === id)?.size ?? null;

  if (!data) {
    return (
      <section className="view-anim">
        <div className="ov-conn">
          {Array.from({ length: 3 }, (_, i) => (
            <div className="cell" key={i} aria-hidden="true">
              <Skel className="ic" w="26px" h={26} />
              <div className="v skel-stack">
                <Skel w="90px" h={13} />
                <Skel w="60px" h={11} />
              </div>
            </div>
          ))}
        </div>
        <div className="stat-grid">
          {Array.from({ length: 4 }, (_, i) => (
            <SkelStat key={i} />
          ))}
        </div>
        <div className="split">
          <div className="panel">
            <div className="panel-head">
              <div>
                <h2>{t("ovThreads")}</h2>
                <p>{t("ovThreadsSub")}</p>
              </div>
              <span className="badge sending" />
            </div>
            <div>
              <div className="skel-worker" aria-hidden="true">
                <Skel w="55%" h={13} />
                <Skel w="85%" h={12} />
              </div>
            </div>
          </div>
          <div className="panel">
            <div className="panel-head">
              <div>
                <h2>{t("ovMgr")}</h2>
                <p>{t("ovMgrSub")}</p>
              </div>
            </div>
            <div />
          </div>
        </div>
      </section>
    );
  }

  const c = qData
    ? qData.counts
    : { queued: 0, sending: 0, sent: 0, failed: 0, unconfirmed: 0 };
  const queued = c["queued"] ?? 0;
  const sending = c["sending"] ?? 0;
  const sent = c["sent"] ?? 0;
  const failedCount = c["failed"] ?? 0;
  const workers = qData?.workers || waStatus?.workers || 1;
  const sum = data.summary.counts;
  const failed = failedCount + (c["unconfirmed"] ?? 0);
  const rate = sent + failedCount ? Math.round((sent / (sent + failedCount)) * 100) : null;
  const errRate = sent + failedCount ? Math.round((failedCount / (sent + failedCount)) * 100) : 0;
  const st = waStatus;

  const connCell = (icon: ReactNode, value: string, sub: string | null, key: string) => (
    <div className="cell" key={key}>
      <span className="ic">{icon}</span>
      <div className="v">
        <span>{value}</span>
        {sub != null ? <small>{sub}</small> : null}
      </div>
    </div>
  );
  const cells = [
    connCell(
      <WifiIcon />,
      waOn && st
        ? st.connected
          ? t("pill_connected")
          : t("pill_other", { state: stateLabel(t, st.state) })
        : t("wa"),
      st ? (st.backend === "waha" ? "WAHA" : st.backend === "neonize" ? "Neonize" : String(st.backend || "")) : "",
      "conn",
    ),
    connCell(
      <PhoneIcon />,
      st && st.account ? ltr(st.account) : "—",
      t("account"),
      "acct",
    ),
  ];
  if (st) {
    cells.push(
      connCell(<GridIcon />, t("parallelPill", { n: String(workers) }), t("ovWorkersStat"), "par"),
    );
  }
  if (st && st.backend === "waha") {
    cells.push(
      connCell(<LinkIcon />, st.public_url ? t("linkSet") : t("linkMissing"), t("rLink"), "link"),
    );
  }

  const sendingJobs = qData
    ? [...qData.jobs].filter((j) => j.status === "sending").sort((a, b) => b.id - a.id)
    : [];
  const recent = qData ? [...qData.jobs].sort((a, b) => b.id - a.id).slice(0, 8) : [];

  return (
    <section className="view-anim">
      <div className="ov-conn">{cells}</div>
      <div className="stat-grid">
        <Stat
          lbl={t("ovTotal")}
          big={String(sum["complete"] ?? 0)}
          sub={t("ovStored", { b: fmtBytes(data.summary.stored_bytes) })}
        />
        <Stat
          lbl={t("ovSent")}
          big={String(sent)}
          sub={rate == null ? "—" : rate + "% " + t("ovDeliveryRate")}
          cls="green"
        />
        <Stat
          lbl={t("ovFlight")}
          big={String(queued + sending)}
          sub={t("ovSending", { s: String(sending) }) + " · " + t("ovWaiting", { q: String(queued) })}
        />
        <div className="stat">
          <div className="lbl">{t("ovFailed")}</div>
          <div className="big red">{String(failed)}</div>
          <div className="sub2">{t("ovErrors", { f: String(failed), r: String(errRate) })}</div>
          {failedCount ? (
            <TextBtn
              icon={<RetryDashIcon />}
              label={t("ovRetryAll", { n: String(failedCount) })}
              count={failedCount}
              className="btn sm stat-retry"
              onClick={retryFailed}
            />
          ) : null}
        </div>
        <Stat
          lbl={t("ovWorkersStat")}
          big={sending + " / " + workers}
          sub={t("ovConfigured", { n: String(workers) })}
          meter={sending / workers}
        />
      </div>
      <div className="split">
        <div className="panel">
          <div className="panel-head">
            <div>
              <h2>{t("ovThreads")}</h2>
              <p>{t("ovThreadsSub")}</p>
            </div>
            <span className="badge sending">
              {t("ovThreadsBadge", { n: String(sendingJobs.length) })}
            </span>
          </div>
          <div>
            {!sendingJobs.length ? (
              <div className="sub2">{t("ovNoThreads")}</div>
            ) : (
              sendingJobs.map((j, i) => {
                const sz = sizeOf(j.upload_id);
                return (
                  <div className="worker-row" key={j.id}>
                    <div className="wr-top">
                      <span className="wtag">{"Worker #" + (j.worker || i + 1)}</span>
                      {j.sent_as === "document" ? (
                        <span className="wtag blue">{t("qModeDoc")}</span>
                      ) : null}
                      <span className="wname">{iso(j.filename || j.upload_id)}</span>
                      {sz != null ? <span className="wsize">{fmtBytes(sz)}</span> : null}
                      <span className="wto">{t("qColTo") + ": " + ltr(j.to)}</span>
                    </div>
                    <div className="wstage">
                      <span className="wstage-l">
                        <span className="spin" aria-hidden="true" />
                        <span>{progressLabel(t, fmtBytes, j.progress)}</span>
                      </span>
                      <span>{t("j_sending")}</span>
                    </div>
                  </div>
                );
              })
            )}
          </div>
        </div>
        <div className="panel">
          <div className="panel-head">
            <div>
              <h2>{t("ovMgr")}</h2>
              <p>{t("ovMgrSub")}</p>
            </div>
          </div>
          <div>
            <div>
              <div className="mini-grid">
                <div className="mini-stat">
                  <div className="lbl">{t("ovActiveWorkers")}</div>
                  <div className="big blue">{sending + " / " + workers}</div>
                </div>
                <div className="mini-stat">
                  <div className="lbl">{t("ovWaitingQ")}</div>
                  <div className="big">{String(queued)}</div>
                </div>
                <div className="mini-stat">
                  <div className="lbl">{t("ovDelivered")}</div>
                  <div className="big green">{String(sent)}</div>
                </div>
                <div className="mini-stat">
                  <div className="lbl">{t("ovDropRate")}</div>
                  <div className={"big" + (failedCount ? " red" : "")}>
                    {(sent + failedCount
                      ? Math.round((failedCount / (sent + failedCount)) * 100)
                      : 0) + "%"}
                  </div>
                </div>
              </div>
              <div className="slider-row">
                <span>{t("ovThrottle")}</span>
                <b>{t("ovWorkersN", { n: String(workers) })}</b>
              </div>
              <input
                type="range"
                min="1"
                max="10"
                value={String(workers)}
                disabled
                aria-label={t("ovThrottle")}
                onChange={() => undefined}
              />
              <div className="slider-labels">
                <span>1</span>
                <span>{"10 (" + t("qMaxActive").replace("/ ", "") + ")"}</span>
              </div>
              <p className="help help-mt">{t("ovSetByEnv")}</p>
            </div>
          </div>
        </div>
      </div>
      <div className="panel">
        <div className="panel-head">
          <div>
            <h2>{t("ovRecent")}</h2>
            <p>{t("ovRecentSub")}</p>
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
              </tr>
            </thead>
            <tbody>
              {recent.map((j) => {
                const sz = sizeOf(j.upload_id);
                return (
                  <tr key={j.id}>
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
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
        <p className="empty" hidden={recent.length > 0}>
          {t("ovNoRecent")}
        </p>
      </div>
    </section>
  );
}
