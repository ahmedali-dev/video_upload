// TikTok naming preview: JS mirror of the server's render_name +
// safe_filename (app/tiktok_profile.py, app/validation.py), ported verbatim
// from the legacy upload page — same {var} substitution order, same
// cleaning: `/` and `\` become `_`, anything other than Unicode
// letters/digits/`.`/`-`/space becomes `_`, whitespace collapses to `_`,
// leading/trailing `._ ` stripped, and an empty (or just "video") result
// falls back to the video id. Preview only: the server renders real names.

const TT_TEMPLATE_VARS = ["username", "date", "index", "id", "title", "n"] as const;
const TT_UNSAFE = /[^\p{L}\p{N}._\- ]/gu;

export function ttSafeFilename(name: string): string {
  const base = String(name || "").replace(/\\/g, "/").split("/").pop() ?? "";
  const dot = base.lastIndexOf(".");
  let stem = base;
  let suffix = "";
  if (dot > 0 && dot < base.length - 1) {
    stem = base.slice(0, dot);
    suffix = base.slice(dot).toLowerCase().replace(TT_UNSAFE, "");
  }
  stem = stem.replace(TT_UNSAFE, "_").replace(/^[ .\_]+|[ .\_]+$/g, "") || "video";
  stem = stem.replace(/\s+/g, "_");
  return stem.slice(0, 120 - suffix.length) + suffix;
}

export interface NameVars {
  username?: string;
  date?: string;
  index?: number;
  videoId?: string;
  title?: string;
}

export function ttRenderName(template: string, vars: NameVars = {}): string {
  const { username = "", date = "", index = 1, videoId = "", title = "" } = vars;
  const values: Record<(typeof TT_TEMPLATE_VARS)[number], string> = {
    username: username || "",
    date: (date || "").trim(),
    index: String(index),
    n: String(index),
    id: videoId || "",
    title: (title || "").trim(),
  };
  let rendered = template || "";
  for (const v of TT_TEMPLATE_VARS) rendered = rendered.split(`{${v}}`).join(values[v]);
  rendered = rendered.replace(/\//g, "_").replace(/\\/g, "_");
  let stem = ttSafeFilename(rendered);
  if (!stem || stem === "video") stem = ttSafeFilename(videoId) || "video";
  return stem;
}

// "20240102" -> "2024-01-02"; anything else passes through unchanged.
export function ttFmtDate(d: string | null | undefined): string {
  return /^\d{8}$/.test(d || "")
    ? `${(d as string).slice(0, 4)}-${(d as string).slice(4, 6)}-${(d as string).slice(6, 8)}`
    : d || "";
}

export const DEFAULT_TEMPLATE = "{username}_{date}_{index}";
