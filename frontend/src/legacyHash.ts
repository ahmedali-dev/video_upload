// Legacy dashboard bookmarks used hash views (/dashboard#videos,
// #queue?status=failed, ...). Phase (f) moved the views to real routes;
// on load, a legacy hash on /dashboard navigates once to the matching
// route, carrying its query string (the SPA views read the same
// parameter names: q/status/sort/order/page, status, video).
const LEGACY_HASH_VIEWS: Record<string, string> = {
  overview: "/dashboard",
  videos: "/dashboard/videos",
  queue: "/dashboard/queue",
  contacts: "/dashboard/contacts",
  thumbnails: "/dashboard/thumbnails",
  dispatcher: "/dashboard/dispatcher",
};

export function legacyHashTarget(pathname: string, hash: string): string | null {
  if (pathname !== "/dashboard") return null;
  const raw = hash.replace(/^#/, "");
  if (!raw) return null;
  const i = raw.indexOf("?");
  const name = i < 0 ? raw : raw.slice(0, i);
  const qs = i < 0 ? "" : raw.slice(i + 1);
  const target = LEGACY_HASH_VIEWS[name];
  if (!target) return null;
  return qs ? `${target}?${qs}` : target;
}
