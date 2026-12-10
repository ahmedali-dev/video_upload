// Dashboard helpers, ported verbatim from the legacy dashboard
// (frontend/src/pages/dashboard/helpers.js + frontend/src/lib/format.js).
// Functions that need the translator take `t` (and fmt helpers) as args.
import { ApiError } from "../../api/client";
import type { JobProgress, QueueJob } from "../../api/client";
import type { StringKey, Translate } from "../../i18n/strings";

export const MiB = 1048576;
export const CC_FLAGS: Record<string, string> = {
  "+966": "\uD83C\uDDF8\uD83C\uDDE6",
  "+971": "\uD83C\uDDE6\uD83C\uDDEA",
  "+965": "\uD83C\uDDF0\uD83C\uDDFC",
  "+974": "\uD83C\uDDF6\uD83C\uDDE6",
  "+973": "\uD83C\uDDE7\uD83C\uDDED",
  "+968": "\uD83C\uDDF4\uD83C\uDDF2",
  "+20": "\uD83C\uDDEA\uD83C\uDDEC",
  "+962": "\uD83C\uDDEF\uD83C\uDDF4",
  "+1": "\uD83C\uDDFA\uD83C\uDDF8",
  "+44": "\uD83C\uDDEC\uD83C\uDDE7",
};
export const FMT_EXT: Record<string, string> = {
  ".mov": "QuickTime",
  ".mp4": "MP4",
  ".m4v": "MP4",
  ".mkv": "Matroska",
  ".avi": "AVI",
  ".webm": "WebM",
};
export const fmtOf = (name: string): string => {
  const m = (name || "").toLowerCase().match(/\.[a-z0-9]+$/);
  return (m && FMT_EXT[m[0]]) || (m ? m[0].slice(1).toUpperCase() : "");
};

export const LOG_LV: Record<string, number> = {
  DEBUG: 10,
  INFO: 20,
  WARNING: 30,
  ERROR: 40,
  CRITICAL: 50,
};

// ---- formatting (legacy lib/format.js) ------------------------------------

export const iso = (s: string): string => "\u2068" + s + "\u2069";
export const ltr = (s: string): string => "\u2066" + s + "\u2069"; // numbers keep LTR order in Arabic text

export function fmtDur(s: number): string {
  s = Math.max(0, Math.round(s));
  const h = Math.floor(s / 3600);
  const m = Math.floor((s % 3600) / 60);
  const x = s % 60;
  return h
    ? `${h}:${String(m).padStart(2, "0")}:${String(x).padStart(2, "0")}`
    : `${m}:${String(x).padStart(2, "0")}`;
}

export const fmtDate = (v: string, lang: string): string => {
  try {
    return new Date(v).toLocaleString(lang === "ar" ? "ar" : undefined, {
      dateStyle: "medium",
      timeStyle: "short",
    });
  } catch {
    return v;
  }
};

export const parseNumbers = (text: string): string[] => [
  ...new Set(text.split(/[\n,;،]+/).map((x) => x.trim()).filter(Boolean)),
];
export const looksLikeNumber = (x: string): boolean => /^\+?[\d\s\-().]{7,22}$/.test(x);
export const defaultCc = (): string => {
  try {
    return localStorage.getItem("vu-cc") || "+966";
  } catch {
    return "+966";
  }
};

export function normNum(x: string, cc?: string): string {
  const d = x.replace(/[\s\-().]/g, "");
  if (d.startsWith("+")) return d;
  if (d.startsWith("00")) return "+" + d.slice(2);
  const code = (cc || defaultCc()).replace("+", "");
  if (d.startsWith(code)) return "+" + d;
  return "+" + code + d.replace(/^0+/, "");
}

// ---- errors / stages / jobs ------------------------------------------------

export function errText(t: Translate): (e: unknown) => string {
  return (e) => {
    if (e instanceof ApiError) {
      if (e.status === 401) return t("e401");
      if (e.status === 404) return t("e404");
      if (e.status === 503) return t("e503", { detail: e.detail });
      if (e.status === 0) return t("eNet");
      return t("eGen", { status: String(e.status) });
    }
    return t("eNet");
  };
}

export function stageText(t: Translate, stage: string): string {
  if (stage === "uploading") return t("pg_uploading");
  if (stage === "converting") return t("pg_converting");
  if (stage === "fetching") return t("pg_fetching");
  if (stage === "sending") return t("pg_sending");
  if (stage === "checking") return t("pg_checking");
  if (stage === "waiting") return t("pg_waiting");
  if (stage === "done") return t("pg_done");
  return t("pg_starting");
}

/* one line of live telemetry for a sending job: the real stage, plus bytes when the stage has them */
export function progressLabel(
  t: Translate,
  fmtBytes: (n: number) => string,
  p: JobProgress | undefined,
): string {
  const prog = p || { stage: "starting", done: 0, total: 0, fraction: null };
  const label = stageText(t, prog.stage);
  return prog.total
    ? label + " · " + fmtBytes(prog.done) + " / " + fmtBytes(prog.total)
    : label;
}

export function relTime(isoTs: string | null): string {
  if (!isoTs) return "";
  const s = Math.max(0, Math.round((Date.now() - new Date(isoTs).getTime()) / 1000));
  if (s < 60) return s + "s";
  if (s < 3600) return Math.floor(s / 60) + "m";
  if (s < 86400) return Math.floor(s / 3600) + "h";
  return Math.floor(s / 86400) + "d";
}

/** The one-line timeline text in the queue table's Timeline column. */
export function timelineText(t: Translate, j: QueueJob): string {
  if (j.status === "queued") return t("qPosition", { pos: String(j.position || "") });
  if (j.status === "sending") return t("qTlSending", { when: relTime(j.created_at) });
  if (j.status === "sent") return t("qTlSent", { when: relTime(j.finished_at || j.created_at) });
  if (j.status === "failed") return t("qTlFailed", { when: relTime(j.finished_at || j.created_at) });
  if (j.status === "unconfirmed")
    return t("qTlUnconfirmed", { when: relTime(j.finished_at || j.created_at) });
  return "—";
}

export function jobStatus(t: Translate, j: QueueJob): string {
  return j.status === "queued"
    ? t("j_queued", { pos: String(j.position || "") }).trim()
    : t(("j_" + j.status) as StringKey);
}

export function thParseTime(x: string): number | null {
  const s = String(x || "").trim();
  if (!s) return null;
  if (s.includes(":")) {
    const p = s.split(":").map(Number);
    if (p.some(isNaN)) return null;
    return p.length === 2 ? (p[0] ?? 0) * 60 + (p[1] ?? 0) : (p[0] ?? 0) * 3600 + (p[1] ?? 0) * 60 + (p[2] ?? 0);
  }
  const n = Number(s);
  return Number.isFinite(n) ? n : null;
}

/**
 * Set a CSS custom property on an element from a ref callback — the
 * CSP-safe way to give an element a dynamic width/position without an
 * inline style prop (CSSOM mutation, not a parsed style attribute; the
 * stylesheet reads it with var()).
 */
export function cssVar(name: string, value: string) {
  return (el: HTMLElement | null): void => {
    el?.style.setProperty(name, value);
  };
}
