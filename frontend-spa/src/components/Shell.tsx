import { useEffect, useState } from "react";
import type { FormEvent, MouseEvent, ReactNode } from "react";
import { Link, NavLink, Outlet, useLocation } from "react-router-dom";
import { useQueryClient } from "@tanstack/react-query";
import { ApiError, getApiKey, setApiKey } from "../api/client";
import { authRequiredFrom, useHealth, useWhatsAppStatus } from "../api/hooks";
import { useI18n } from "../i18n/I18nContext";
import { stateLabel } from "../i18n/strings";
import type { StringKey } from "../i18n/strings";
import {
  ChevronIcon,
  ConnectIcon,
  ContactsIcon,
  DispatchIcon,
  GlobeIcon,
  KeyIcon,
  MenuIcon,
  OverviewIcon,
  PlusIcon,
  QueueIcon,
  ThumbsIcon,
  UploadIcon,
  VideosIcon,
} from "./icons";
import { useDashboard } from "../pages/dashboard/context";
import { ltr } from "../pages/dashboard/helpers";
import { SearchIcon } from "../pages/dashboard/icons";
import "./Shell.css";

// Layout route: legacy Nav design (frosted sidebar, 68px collapsed rail,
// mobile drawer, sticky appbar) adapted to router links. All styling lives
// in Shell.css / index.css — zero inline style props, per the strict CSP.
//
// Nav targets are all real SPA routes now (phase d): the six dashboard
// views are nested routes under /dashboard, so every item is a NavLink
// and aria-current comes from the router. Dispatcher/Queue/Contacts hide
// unless WhatsApp is on (legacy tabsVisible; on the WhatsApp page queue
// and contacts always show, as legacy did). Counts and the recent-jobs
// card read the shared dashboard state.
const SIDE_STORAGE = "vu-side";

interface NavItem {
  to: string;
  labelKey: StringKey;
  icon: ReactNode;
  end?: boolean;
  tagKey?: StringKey;
  count?: number | null;
  hidden?: boolean;
}

export default function Shell() {
  const { t, toggleLang } = useI18n();
  const queryClient = useQueryClient();
  const health = useHealth();
  const wa = useWhatsAppStatus();
  const dash = useDashboard();
  const location = useLocation();
  const onDashboard = dash.view !== null;
  const onWhatsAppPage = location.pathname === "/whatsapp";
  const authRequired = authRequiredFrom(health.data);

  const [collapsed, setCollapsed] = useState<boolean>(() => {
    try {
      return localStorage.getItem(SIDE_STORAGE) === "collapsed";
    } catch {
      return false;
    }
  });
  const [sideOpen, setSideOpen] = useState(false);
  const [savedKey, setSavedKey] = useState<string>(() => getApiKey());
  const [keyOpen, setKeyOpen] = useState(false);
  const [keyDraft, setKeyDraft] = useState<string>(() => getApiKey());

  const showKeyRow = authRequired && (savedKey.trim() === "" || keyOpen);
  // "Key OK" only once a call with the saved key has succeeded (the
  // dashboard uploads load, or the WhatsApp status call).
  const keyOk = savedKey.trim() !== "" && (wa.isSuccess || dash.keyOk);

  useEffect(() => {
    if (!sideOpen) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") setSideOpen(false);
    };
    const onResize = () => {
      if (window.innerWidth > 960) setSideOpen(false);
    };
    document.addEventListener("keydown", onKey);
    window.addEventListener("resize", onResize);
    return () => {
      document.removeEventListener("keydown", onKey);
      window.removeEventListener("resize", onResize);
    };
  }, [sideOpen]);

  const toggleCollapse = () => {
    // On mobile the button only closes the drawer (legacy behaviour).
    if (window.innerWidth <= 960) {
      setSideOpen(false);
      return;
    }
    setCollapsed((v) => {
      const next = !v;
      try {
        if (next) localStorage.setItem(SIDE_STORAGE, "collapsed");
        else localStorage.removeItem(SIDE_STORAGE);
      } catch {
        // storage unavailable: rail state just won't persist
      }
      return next;
    });
  };

  const navClick = (e: MouseEvent<HTMLElement>) => {
    if ((e.target as HTMLElement).closest("a") && window.innerWidth <= 960) {
      setSideOpen(false);
    }
  };

  const toggleKeyRow = () => {
    setKeyDraft(getApiKey());
    setKeyOpen((v) => !v);
  };

  const saveKey = (e: FormEvent) => {
    e.preventDefault();
    setApiKey(keyDraft);
    setSavedKey(getApiKey());
    setKeyOpen(false);
    // Refetch health/status (and everything else) with the new key.
    void queryClient.invalidateQueries();
  };

  // WhatsApp state text shared by the sidebar foot card and the appbar pill.
  const waState = wa.data
    ? wa.data.enabled
      ? wa.data.connected
        ? "connected"
        : wa.data.state
      : "disabled"
    : null;
  const waText = wa.data
    ? wa.data.connected
      ? t("pill_connected")
      : t("pill_other", { state: stateLabel(t, waState ?? "") })
    : wa.error instanceof ApiError && wa.error.status === 401
      ? t("needKey")
      : wa.error
        ? t("cannotReach")
        : authRequired && savedKey.trim() === ""
          ? t("needKey")
          : t("loading");
  const dotClass = wa.data?.connected
    ? "dot ok"
    : wa.data && wa.data.enabled
      ? "dot bad"
      : "dot";
  const pillClass = wa.data?.connected
    ? "pill ok"
    : wa.data && wa.data.enabled
      ? "pill bad"
      : "pill";

  const queueCount = dash.qData
    ? (dash.qData.counts["queued"] ?? 0) + (dash.qData.counts["sending"] ?? 0)
    : 0;
  const items: NavItem[] = [
    { to: "/dashboard", labelKey: "navOverview", icon: <OverviewIcon />, end: true },
    { to: "/upload", labelKey: "navUpload", icon: <UploadIcon />, tagKey: "navDropzone" },
    { to: "/dashboard/videos", labelKey: "navVideos", icon: <VideosIcon /> },
    {
      to: "/dashboard/thumbnails",
      labelKey: "navThumbs",
      icon: <ThumbsIcon />,
      count: dash.extractsTotal,
    },
    {
      to: "/dashboard/dispatcher",
      labelKey: "navDispatch",
      icon: <DispatchIcon />,
      hidden: !dash.waOn,
    },
    {
      to: "/dashboard/queue",
      labelKey: "navQueue",
      icon: <QueueIcon />,
      count: queueCount,
      hidden: !(dash.waOn || onWhatsAppPage),
    },
    {
      to: "/dashboard/contacts",
      labelKey: "navContacts",
      icon: <ContactsIcon />,
      count: dash.contacts?.length ?? 0,
      hidden: !(dash.waOn || onWhatsAppPage),
    },
    { to: "/whatsapp", labelKey: "navConnect", icon: <ConnectIcon /> },
  ];
  const recentJobs = (dash.qData?.jobs ?? []).slice(0, 4);
  const workers = dash.qData?.workers || wa.data?.workers;

  const shellClass =
    "shell" + (collapsed ? " collapsed" : "") + (sideOpen ? " side-open" : "");

  return (
    <div className={shellClass}>
      <aside className="sidebar" id="sidebar">
        <div className="side-top">
          <Link className="brand" to="/dashboard" aria-label={t("brand")}>
            <span className="mark" aria-hidden="true" />
            <span className="bname">{t("brand")}</span>
            <span className="pro">{t("preview")}</span>
          </Link>
          <button
            className="side-collapse"
            type="button"
            aria-expanded={!collapsed}
            aria-label={t("sideCollapse")}
            title={t("sideCollapse")}
            onClick={toggleCollapse}
          >
            <ChevronIcon />
          </button>
        </div>
        <nav className="nav" aria-label={t("navOps")} onClick={navClick}>
          <div className="nav-group">{t("navOps")}</div>
          {items
            .filter((item) => !item.hidden)
            .map((item) => (
              <NavLink
                key={item.labelKey}
                to={item.to}
                end={item.end}
                title={t(item.labelKey)}
              >
                {item.icon}
                <span>{t(item.labelKey)}</span>
                {item.tagKey ? <span className="tag">{t(item.tagKey)}</span> : null}
                {item.count ? <span className="count">{item.count}</span> : null}
              </NavLink>
            ))}
          {recentJobs.length ? (
            <div className="side-recent">
              <div className="nav-group">{t("sideRecent")}</div>
              <div className="side-card">
                <div>
                  {recentJobs.map((j) => (
                    <Link className="side-row" key={j.id} to="/dashboard/queue">
                      <span className="side-av">
                        {(j.filename || "?").trim().charAt(0) || "?"}
                      </span>
                      <span className="side-meta">
                        <div className="side-name">{j.filename || j.upload_id}</div>
                        <div className="side-sub">{ltr(j.to)}</div>
                      </span>
                      <span className={"side-pill " + j.status}>
                        {j.status === "queued"
                          ? t("j_queued", { pos: "1" }).replace(/\s*#\d+$/, "")
                          : t(("j_" + j.status) as StringKey)}
                      </span>
                    </Link>
                  ))}
                </div>
                <Link className="side-all" to="/dashboard/queue">
                  <svg viewBox="0 0 24 24" aria-hidden="true">
                    <path d="m6 9 6 6 6-6" />
                  </svg>
                  <span>{t("sideAllJobs")}</span>
                </Link>
              </div>
            </div>
          ) : null}
        </nav>
        <div className="side-foot">
          <div className="side-conn">
            <span className={dotClass} aria-hidden="true" />
            <span className="side-conn-text">
              <span>{waText}</span>
              {wa.data?.account ? <small>{wa.data.account}</small> : null}
            </span>
          </div>
        </div>
      </aside>
      <button
        className="side-backdrop"
        type="button"
        aria-label={t("close")}
        onClick={() => setSideOpen(false)}
      />

      <div className="main">
        <header className="appbar" aria-label={t("brand")}>
          <div className="appbar-in">
            <button
              className="chip icon-btn side-menu-btn"
              type="button"
              aria-controls="sidebar"
              aria-expanded={sideOpen}
              aria-label={t("sideMenu")}
              title={t("sideMenu")}
              onClick={() => setSideOpen(true)}
            >
              <MenuIcon />
            </button>
            <span className="mark" aria-hidden="true" />
            {onDashboard ? (
              <label className="search top-search">
                <SearchIcon />
                <input
                  type="search"
                  autoComplete="off"
                  placeholder={t("search")}
                  aria-label={t("search")}
                  value={dash.topQ}
                  onChange={(e) => dash.topSearch(e.target.value)}
                />
                <kbd>⌘K</kbd>
              </label>
            ) : null}
            <div className="appbar-end">
              {onDashboard && wa.data?.backend ? (
                <span className="pill plain">
                  {t("backend") +
                    ": " +
                    (wa.data.backend === "waha"
                      ? "WAHA"
                      : wa.data.backend === "neonize"
                        ? "Neonize"
                        : wa.data.backend)}
                </span>
              ) : null}
              {onDashboard && dash.waOn && workers ? (
                <span className="pill plain">
                  {workers === 1
                    ? t("parallelPill1")
                    : t("parallelPill", { n: String(workers) })}
                </span>
              ) : null}
              <Link
                className={pillClass}
                to={dash.waOn ? "/dashboard/queue" : "/whatsapp"}
              >
                {waText}
              </Link>
              {authRequired ? (
                <button
                  className="chip icon-btn"
                  type="button"
                  aria-controls="keyRow"
                  aria-expanded={showKeyRow}
                  aria-label={keyOk ? t("keyOk") : t("keyShort")}
                  title={keyOk ? t("keyOk") : t("keyShort")}
                  onClick={toggleKeyRow}
                >
                  <KeyIcon />
                </button>
              ) : null}
              <button
                className="chip icon-btn"
                type="button"
                aria-label={`${t("switchLang")}: ${t("langLabel")}`}
                title={t("langLabel")}
                onClick={toggleLang}
              >
                <GlobeIcon />
              </button>
              <Link
                className="btn primary sm icon"
                to="/upload"
                aria-label={t("newUpload")}
                title={t("newUpload")}
              >
                <PlusIcon />
              </Link>
            </div>
          </div>
        </header>

        <main className={"content" + (onDashboard ? " content-wide" : "")}>
          {showKeyRow ? (
            <form className="key-row" id="keyRow" onSubmit={saveKey}>
              <label className="key-label" htmlFor="apiKeyInput">
                {t("key")}
              </label>
              <input
                id="apiKeyInput"
                className="key-input"
                type="password"
                autoComplete="off"
                spellCheck={false}
                value={keyDraft}
                onChange={(e) => setKeyDraft(e.target.value)}
              />
              <button className="btn primary sm" type="submit">
                {t("save")}
              </button>
              <span className="key-hint">{t("keyHint")}</span>
            </form>
          ) : null}
          <Outlet />
        </main>
      </div>
    </div>
  );
}
