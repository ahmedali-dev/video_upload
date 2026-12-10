import { useEffect, useRef } from "react";
import { Link, Outlet } from "react-router-dom";
import { useI18n } from "../../i18n/I18nContext";
import type { StringKey } from "../../i18n/strings";
import { useDashboard } from "./context";
import type { DashboardView } from "./context";
import { CheckAllIcon, CloseDashIcon, IconBtn, SendDashIcon } from "./icons";
import "./dashboard.css";

// Dashboard chrome, ported from the legacy main.jsx: message line, page
// head (eyebrow/title/sub per view), the nested view, and the selection
// bar. View changes scroll to top and focus the title, like legacy.
const HEADINGS: Record<DashboardView, { title: StringKey; sub: StringKey }> = {
  overview: { title: "ovTitle", sub: "ovSub" },
  videos: { title: "dashTitle", sub: "dashSub" },
  queue: { title: "qTitle", sub: "qSub" },
  contacts: { title: "cTitle", sub: "cSub" },
  thumbnails: { title: "thTitle", sub: "thSub" },
  dispatcher: { title: "dpTitle", sub: "dpSub" },
};

export function DashboardLayout() {
  const { t, lang } = useI18n();
  const dash = useDashboard();
  const view = dash.view ?? "overview";
  const titleRef = useRef<HTMLHeadingElement>(null);
  const prevViewRef = useRef<DashboardView | null>(null);

  const heading = HEADINGS[view];
  const sub =
    view === "queue" && dash.qData?.parallel_same_number ? t("qSubParallel") : t(heading.sub);

  useEffect(() => {
    document.title = t(heading.title) + " · " + t("brand");
  }, [heading.title, lang, t]);

  const { msg, clearMsg } = dash;
  useEffect(() => {
    const prev = prevViewRef.current;
    const changed = prev !== null && prev !== view;
    prevViewRef.current = view;
    if (changed) {
      if (msg?.queueLink) clearMsg();
      window.scrollTo(0, 0);
      titleRef.current?.focus({ preventScroll: true });
    }
    // msg intentionally read at view-change time only
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [view]);

  const showSelbar = dash.selected.size > 0 && dash.waOn && view === "videos";

  return (
    <div className="dashboard-page">
      <p role="status" aria-live="polite" className={"msg" + (msg ? " " + msg.kind : "")}>
        {msg ? msg.text : ""}
        {msg?.queueLink ? (
          <Link className="follow" to="/dashboard/queue">
            {t("viewQueue")}
          </Link>
        ) : null}
      </p>
      <div className="page-head">
        <div className="titles">
          <div className="eyebrow">{view === "overview" ? t("ovEyebrow") : ""}</div>
          <h1 id="dashTitle" tabIndex={-1} ref={titleRef}>
            {t(heading.title)}
          </h1>
          <p className="sub">{sub}</p>
        </div>
      </div>
      <Outlet />
      <div className="selbar" hidden={!showSelbar}>
        <span>
          <b>{t("selN", { n: String(dash.selected.size) })}</b> <span>{t("selT")}</span>
        </span>
        <span className="actions">
          <IconBtn
            icon={<CheckAllIcon />}
            label={t("selPage")}
            onClick={dash.selectPageComplete}
          />
          <IconBtn icon={<CloseDashIcon />} label={t("selClear")} onClick={dash.clearSelection} />
          <IconBtn
            icon={<SendDashIcon />}
            label={t("selSend")}
            className="btn primary"
            onClick={() => dash.openDispatch([...dash.selected])}
          />
        </span>
      </div>
    </div>
  );
}
