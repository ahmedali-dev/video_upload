import { useEffect, useRef, useState } from "react";
import type { UploadItem } from "../../api/client";
import { useI18n } from "../../i18n/I18nContext";
import type { StringKey } from "../../i18n/strings";
import { useDashboard } from "./context";
import { Dropdown } from "../../components/Dropdown";
import { cssVar, fmtDate, fmtDur, iso } from "./helpers";
import {
  ChevLeftIcon,
  ChevRightIcon,
  CloseDashIcon,
  DownIcon,
  IconBtn,
  ImageIcon,
  PencilIcon,
  RefreshIcon,
  SearchIcon,
  TextBtn,
  TrashFillIcon,
  WaSendIcon,
} from "./icons";
import { Skel } from "./Stat";
import { fetchThumb, thumbUrl } from "./thumb";

// Videos view, ported from the legacy VideosView.jsx: tiles, filter bar,
// video-card grid, pager. Search debounces 250 ms before it hits the
// server (word-based, Arabic-aware — the server does the matching).
const PAGE = 24;

function SkelCard() {
  return (
    <div className="skel-card" aria-hidden="true">
      <div className="skel skel-thumb" />
      <div className="skel-foot">
        <Skel w="72%" h={12} />
        <Skel w="45%" h={12} />
      </div>
    </div>
  );
}

function VideoCard({ item, i }: { item: UploadItem; i: number }) {
  const { t, lang, fmtBytes } = useI18n();
  const dash = useDashboard();
  const [thumb, setThumb] = useState<string | null>(() => thumbUrl(item));
  useEffect(() => {
    let live = true;
    if (item.thumbnail_url) {
      void fetchThumb(item).then((u) => {
        if (live) setThumb(u);
      });
    }
    return () => {
      live = false;
    };
  }, [item]);

  const picked = dash.selected.has(item.upload_id);
  const phText =
    item.status === "uploading"
      ? t("uploadingNow")
      : item.thumbnail_status === "pending"
        ? t("making")
        : item.thumbnail_status === "failed"
          ? t("thumbFailed")
          : item.thumbnail_status === "unavailable"
            ? t("thumbNoFfmpeg")
            : t("noThumb");

  const bits = [fmtBytes(item.size || 0)];
  if (item.duration_seconds) bits.push(fmtDur(item.duration_seconds));
  if (item.width && item.height) bits.push(`${item.width}×${item.height}`);
  if (item.whatsapp_copy) {
    bits.push(t("waCopy", { size: fmtBytes(item.whatsapp_copy.size_bytes) }));
  }

  const footText = item.error
    ? item.error
    : item.filename && item.filename !== item.title
      ? iso(item.filename)
      : fmtDate(item.completed_at || item.created_at || "", lang);

  return (
    <article
      className={"vcard" + (picked ? " picked" : "")}
      ref={cssVar("--d", Math.min(i, 11) * 45 + "ms")}
    >
      <div className="thumb">
        {thumb ? <img alt="" src={thumb} /> : null}
        {item.status !== "uploading" ? (
          <span title={item.thumbnail_error || undefined}>{phText}</span>
        ) : null}
        <div className="shade" />
        {item.status === "complete" && dash.waOn ? (
          <label className="sel">
            <input
              type="checkbox"
              checked={picked}
              aria-label={t("pick", { name: item.title || item.filename })}
              onChange={(e) => dash.toggleSelect(item.upload_id, e.target.checked)}
            />
            <span className="box" aria-hidden="true">
              <svg viewBox="0 0 24 24">
                <path d="M20 6 9 17l-5-5" />
              </svg>
            </span>
          </label>
        ) : null}
        <span className={"badge " + item.status}>{t(("s_" + item.status) as StringKey)}</span>
        {item.status === "complete" ? (
          <button
            type="button"
            className="play"
            aria-label={t("play") + " " + (item.title || item.filename)}
            onClick={() => dash.play(item)}
          />
        ) : null}
        {item.status === "complete" ? (
          <div className="rail">
            {dash.waOn ? (
              <button
                type="button"
                className="icobtn"
                title={t("wa")}
                aria-label={t("wa")}
                onClick={() => dash.openDispatch([item.upload_id])}
              >
                <span aria-hidden="true">
                  <WaSendIcon />
                </span>
              </button>
            ) : null}
            <button
              type="button"
              className="icobtn"
              title={t("thNav")}
              aria-label={t("thNav")}
              onClick={() => dash.openThumbs(item.upload_id)}
            >
              <span aria-hidden="true">
                <ImageIcon />
              </span>
            </button>
            <button
              type="button"
              className="icobtn"
              title={t("download")}
              aria-label={t("download")}
              onClick={() => dash.download(item)}
            >
              <span aria-hidden="true">
                <DownIcon />
              </span>
            </button>
            <button
              type="button"
              className="icobtn danger"
              title={t("del")}
              aria-label={t("del")}
              onClick={() => dash.removeVideo(item)}
            >
              <span aria-hidden="true">
                <TrashFillIcon />
              </span>
            </button>
          </div>
        ) : null}
        <div className="vinfo">
          <div className="vtitle" dir="auto">
            {item.title || item.filename}
          </div>
          <div className="vmeta">
            {item.status === "uploading" ? t("s_uploading") : bits.join(" · ")}
          </div>
        </div>
        {item.status === "uploading" ? <span className="spin" aria-hidden="true" /> : null}
        {item.status === "complete" ? (
          <div className="scrub scrub-full">
            <i />
            <b />
          </div>
        ) : null}
      </div>
      <div className="vfoot">
        <span
          className={"vfile" + (item.error ? " err2" : "")}
          dir={item.error ? undefined : item.filename && item.filename !== item.title ? "auto" : undefined}
          title={item.error || undefined}
        >
          {footText}
        </span>
        {item.status === "complete" ? (
          <>
            <TextBtn icon={<PencilIcon />} label={t("rename")} onClick={() => dash.rename(item)} />
            <TextBtn icon={<ImageIcon />} label={t("thumb")} onClick={() => dash.newThumb(item)} />
            {item.whatsapp_copy ? (
              <TextBtn
                icon={<DownIcon />}
                label={t("waCopyDl")}
                onClick={() => dash.downloadWa(item)}
              />
            ) : null}
          </>
        ) : null}
      </div>
    </article>
  );
}

export function VideosView() {
  const { t, fmtBytes } = useI18n();
  const dash = useDashboard();
  const { data, q, setQ, statusF, setStatusF, sort, setSort, order, setOrder, auto, setAuto, skip, setSkip } =
    dash;

  // Debounced search input (legacy: 250 ms before the query changes).
  const [input, setInput] = useState(q);
  const timerRef = useRef<number | undefined>(undefined);
  useEffect(() => setInput(q), [q]);
  const onSearch = (value: string): void => {
    setInput(value);
    if (timerRef.current !== undefined) window.clearTimeout(timerRef.current);
    timerRef.current = window.setTimeout(() => setQ(value), 250);
  };
  const clearSearch = (): void => {
    if (timerRef.current !== undefined) window.clearTimeout(timerRef.current);
    setInput("");
    setQ("");
  };

  const searchBar = (withFilters: boolean) => (
    <div className="bar">
      <div className="search">
        <SearchIcon />
        <input
          type="search"
          autoComplete="off"
          value={input}
          onChange={(e) => onSearch(e.target.value)}
          placeholder={t("search")}
          aria-label={t("search")}
        />
        {withFilters ? (
          <button
            className="clear"
            type="button"
            hidden={!input}
            aria-label={t("clearSearch")}
            onClick={clearSearch}
          >
            <CloseDashIcon />
          </button>
        ) : null}
      </div>
      {withFilters ? (
        <>
          <Dropdown
            value={statusF}
            onChange={setStatusF}
            options={[
              { value: "", label: t("all") },
              ...["uploading", "complete", "aborted", "expired", "rejected", "deleted"].map(
                (s) => ({ value: s, label: t(("s_" + s) as StringKey) }),
              ),
            ]}
          />
          <Dropdown
            value={sort}
            onChange={setSort}
            options={["created_at", "size", "filename", "duration_seconds"].map((s) => ({
              value: s,
              label: t(("sort_" + s) as StringKey),
            }))}
          />
          <Dropdown
            value={order}
            onChange={setOrder}
            options={[
              { value: "desc", label: t("desc") },
              { value: "asc", label: t("asc") },
            ]}
          />
          <label className="switch">
            <input
              type="checkbox"
              checked={auto}
              onChange={(e) => setAuto(e.target.checked)}
            />
            <span className="track" aria-hidden="true" />
            <span>{t("auto")}</span>
          </label>
          <IconBtn icon={<RefreshIcon />} label={t("refresh")} onClick={dash.refreshUploads} />
        </>
      ) : null}
    </div>
  );

  if (!data) {
    return (
      <section className="view-anim">
        <div className="tiles" />
        {searchBar(false)}
        <div className="grid">
          {Array.from({ length: 8 }, (_, i) => (
            <SkelCard key={i} />
          ))}
        </div>
      </section>
    );
  }

  const c = data.summary.counts;
  const other = (c["aborted"] ?? 0) + (c["expired"] ?? 0) + (c["rejected"] ?? 0);
  const defs: Array<[StringKey, string, string | null]> = [
    ["tStored", fmtBytes(data.summary.stored_bytes), ""],
    ["tVideos", String(c["complete"] ?? 0), "complete"],
    ["tUploading", String(c["uploading"] ?? 0), "uploading"],
    ["tOther", String(other), null],
  ];
  const n = data.total;

  return (
    <section className="view-anim">
      <div className="tiles">
        {defs.map(([label, value, filter]) => (
          <button
            key={label}
            type="button"
            className={"tile" + (filter && statusF === filter ? " on" : "")}
            disabled={!filter}
            onClick={filter ? () => setStatusF(statusF === filter ? "" : filter) : undefined}
          >
            <b>{value}</b>
            <span>{t(label)}</span>
          </button>
        ))}
      </div>
      {searchBar(true)}
      <div className="grid">
        {data.items.map((item, i) => (
          <VideoCard key={item.upload_id} item={item} i={i} />
        ))}
      </div>
      <p className="empty" hidden={n > 0}>
        {q || statusF ? t("none") : t("noneYet")}
      </p>
      <div className="pager" hidden={n <= PAGE}>
        <IconBtn
          icon={<ChevLeftIcon />}
          label={t("prev")}
          disabled={data.skip <= 0}
          onClick={() => setSkip(Math.max(0, skip - PAGE))}
        />
        <span className="num">
          {t("range", {
            a: String(n ? data.skip + 1 : 0),
            b: String(data.skip + data.items.length),
            n: String(n),
          })}
        </span>
        <IconBtn
          icon={<ChevRightIcon />}
          label={t("next")}
          disabled={data.skip + PAGE >= n}
          onClick={() => setSkip(skip + PAGE)}
        />
      </div>
    </section>
  );
}
