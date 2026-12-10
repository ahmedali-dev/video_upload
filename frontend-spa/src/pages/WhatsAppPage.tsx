import { useCallback, useEffect, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { useQueryClient } from "@tanstack/react-query";
import {
  ApiError,
  connectWhatsApp,
  fetchWhatsAppQr,
  getApiKey,
  logoutWhatsApp,
} from "../api/client";
import { authRequiredFrom, useHealth, useWhatsAppStatus } from "../api/hooks";
import {
  ArrowRightIcon,
  LogoutIcon,
  QrIcon,
  RefreshIcon,
} from "../components/icons";
import { useI18n } from "../i18n/I18nContext";
import { waStateLabel } from "../i18n/strings";
import "./whatsapp/whatsapp.css";

// WhatsApp connect page (phase e): port of the legacy /whatsapp page —
// same panels, strings, endpoints and cadences. Status comes from the
// shared ["whatsapp-status"] query (the shell pill reads the same cache
// entry) at the legacy 2 s cadence while this page is open. The QR PNG is
// fetched as a blob with the X-API-Key header and shown via an object URL
// (an <img> cannot send the header), refreshed at most every 5 s because
// a WhatsApp QR code lives ~20 s. The key row / language / sidebar are
// the shell's, as on the other ported pages. Logout has no confirm —
// the legacy page never had one.
export default function WhatsAppPage() {
  const { t } = useI18n();
  const queryClient = useQueryClient();
  const health = useHealth();
  const wa = useWhatsAppStatus(2000);
  const authRequired = authRequiredFrom(health.data);

  const [actionMsg, setActionMsg] = useState("");
  const [qr, setQr] = useState<string | null>(null); // object URL, null = spinner
  const [connectBusy, setConnectBusy] = useState(false);
  const [logoutBusy, setLogoutBusy] = useState(false);

  const tRef = useRef(t);
  tRef.current = t;
  const qrUrlRef = useRef<string | null>(null);
  const lastQrAtRef = useRef(0);
  const qrBusyRef = useRef(false);

  const clearQr = useCallback(() => {
    if (qrUrlRef.current) URL.revokeObjectURL(qrUrlRef.current);
    qrUrlRef.current = null;
    setQr(null);
  }, []);

  const loadQr = useCallback(
    async (force: boolean) => {
      // qrBusy keeps a slow fetch (WAHA can take seconds) from overlapping
      // the next one; the 5 s throttle keeps the code on screen fresh
      // without hammering the endpoint on every 2 s status poll.
      if (qrBusyRef.current) return;
      if (!force && Date.now() - lastQrAtRef.current < 5000) return;
      lastQrAtRef.current = Date.now();
      qrBusyRef.current = true;
      try {
        const blob = await fetchWhatsAppQr();
        if (qrUrlRef.current) URL.revokeObjectURL(qrUrlRef.current);
        const url = URL.createObjectURL(blob);
        qrUrlRef.current = url;
        setQr(url);
      } catch (e) {
        if (e instanceof ApiError && e.status === 401) {
          setActionMsg(tRef.current("eKey"));
        } else if (e instanceof ApiError && e.status !== 0) {
          clearQr(); // 404/409/503: no code right now — keep waiting
        }
        // Network failure: leave the frame as-is, like the legacy page.
      } finally {
        qrBusyRef.current = false;
      }
    },
    [clearQr],
  );

  // Every successful status poll: clear any action message (the legacy
  // loadStatus did the same) and refresh the QR while waiting to link.
  const statusUpdatedAt = wa.dataUpdatedAt;
  const statusData = wa.data;
  useEffect(() => {
    if (!statusData) return;
    setActionMsg("");
    if (!statusData.connected && statusData.enabled !== false) {
      void loadQr(false);
    }
  }, [statusData, statusUpdatedAt, loadQr]);

  // Revoke the object URL on unmount (refresh already revokes the old one).
  useEffect(
    () => () => {
      if (qrUrlRef.current) URL.revokeObjectURL(qrUrlRef.current);
    },
    [],
  );

  const refreshStatus = useCallback(() => {
    void queryClient.invalidateQueries({ queryKey: ["whatsapp-status"] });
  }, [queryClient]);

  const doConnect = async () => {
    setConnectBusy(true);
    try {
      await connectWhatsApp();
    } catch (e) {
      if (e instanceof ApiError && e.status === 401) setActionMsg(t("eKey"));
      else if (e instanceof ApiError && e.status === 0) setActionMsg(t("waENet"));
      else if (e instanceof ApiError && e.status !== 409) {
        setActionMsg(e.detail || t("eConnect"));
      }
      // 409: silent, like the legacy page (already linking / linked).
    }
    setConnectBusy(false);
    lastQrAtRef.current = 0;
    refreshStatus();
    void loadQr(true);
  };

  const doLogout = async () => {
    setLogoutBusy(true);
    try {
      await logoutWhatsApp();
    } catch (e) {
      if (e instanceof ApiError && e.status === 401) setActionMsg(t("eKey"));
      else if (e instanceof ApiError && e.status === 0) setActionMsg(t("waENet"));
      else if (e instanceof ApiError) setActionMsg(e.detail || t("eLogout"));
    }
    setLogoutBusy(false);
    lastQrAtRef.current = 0;
    refreshStatus();
    void loadQr(true);
  };

  // Message line: an action error wins; otherwise the status/health error
  // the legacy page would have shown (401 → wrong key, unreachable →
  // could-not-reach; other HTTP errors were silent there and stay silent).
  const statusMsg =
    wa.error instanceof ApiError && wa.error.status === 401
      ? t("eKey")
      : wa.error instanceof ApiError && wa.error.status === 0
        ? t("waENet")
        : health.error instanceof ApiError && health.error.status === 0
          ? t("waENet")
          : authRequired && getApiKey().trim() === ""
            ? t("eKey")
            : "";
  const msg = actionMsg || statusMsg;

  // Until the first status lands the legacy page rendered its default
  // {state:"disabled"} — the off panel for a beat. Same here.
  const st = wa.data ?? { enabled: false, state: "disabled", connected: false };
  const disabled = st.enabled === false || st.state === "disabled";
  const connected = !!st.connected;
  const pillClass =
    "pill" +
    (st.connected ? " ok" : "") +
    (st.state === "error" || st.state === "logged_out" ? " bad" : "");

  return (
    <section className="whatsapp-page">
      <p id="msg" role="status" aria-live="polite">
        {msg}
      </p>

      <div className="page-head">
        <div className="eyebrow">{t("eyebrow")}</div>
        <h1>{t("waTitle")}</h1>
        <p className="sub">{t("waSub")}</p>
      </div>

      <div className="panel" id="statusPanel">
        <h2>{t("stTitle")}</h2>
        <p>
          <span className={pillClass} id="stPill">
            {waStateLabel(t, st.state)}
          </span>
        </p>
        <dl className="kv">
          <dt>{t("backend")}</dt>
          <dd id="stBackend">{st.backend || "—"}</dd>
          <dt>{t("stAccountL")}</dt>
          <dd id="stAccount">{st.account ? "+" + st.account : "—"}</dd>
          <dt hidden={!st.error}>{t("stErrL")}</dt>
          <dd id="stErr" hidden={!st.error}>
            {st.error || ""}
          </dd>
        </dl>
      </div>

      <div className="panel" id="qrPanel" hidden={disabled || connected}>
        <h2>{t("qrTitle")}</h2>
        <p>{t("qrSub")}</p>
        <div className="qr-wrap">
          <div className="qr-frame" id="qrFrame">
            <span className="spin" id="qrSpin" hidden={!!qr} />
            <img id="qrImg" alt="" src={qr || undefined} hidden={!qr} />
          </div>
          <ol className="steps">
            <li dangerouslySetInnerHTML={{ __html: t("step1") }} />
            <li dangerouslySetInnerHTML={{ __html: t("step2") }} />
            <li dangerouslySetInnerHTML={{ __html: t("step3") }} />
          </ol>
        </div>
        <p className="sub qr-note">{t("qrNote")}</p>
        <div className="actions">
          <button
            id="waConnect"
            className="btn primary icon"
            type="button"
            title={t("connect")}
            aria-label={t("connect")}
            disabled={connectBusy}
            onClick={() => void doConnect()}
          >
            <QrIcon />
          </button>
          <button
            id="waRefresh"
            className="btn icon"
            type="button"
            title={t("refreshQr")}
            aria-label={t("refreshQr")}
            onClick={() => void loadQr(true)}
          >
            <RefreshIcon />
          </button>
          <span className="hint">{t("qrHint")}</span>
        </div>
      </div>

      <div className="panel" id="okPanel" hidden={disabled || !connected}>
        <div className="ok-big">
          <span className="tick" aria-hidden="true">
            <svg viewBox="0 0 24 24">
              <path d="m5 13 4 4L19 7" />
            </svg>
          </span>
          <div>
            <h2>{t("okTitle")}</h2>
            <p>{t("okSub")}</p>
          </div>
        </div>
        <div className="actions">
          <Link
            id="waDash"
            className="btn icon"
            to="/dashboard"
            title={t("goDash")}
            aria-label={t("goDash")}
          >
            <ArrowRightIcon />
          </Link>
          <button
            id="waLogout"
            className="btn outline-danger icon"
            type="button"
            title={t("disconnect")}
            aria-label={t("disconnect")}
            disabled={logoutBusy}
            onClick={() => void doLogout()}
          >
            <LogoutIcon />
          </button>
          <span className="hint">{t("okHint")}</span>
        </div>
      </div>

      <div className="panel" id="offPanel" hidden={!disabled}>
        <h2>{t("offTitle")}</h2>
        <p>{t("offSub")}</p>
      </div>
    </section>
  );
}
