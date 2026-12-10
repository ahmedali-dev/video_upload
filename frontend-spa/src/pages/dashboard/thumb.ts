import { apiBlob } from "../../api/client";
import type { UploadItem } from "../../api/client";

// Thumbnail blob cache, ported from the legacy dashboard thumb.js: the
// image endpoints need the X-API-Key header, so the bytes are fetched and
// shown through an object URL, keyed by upload_id:updated_at so a
// regenerated thumbnail replaces the cached one.
const cache = new Map<string, string>();
const pending = new Map<string, Promise<string | null>>();

export function thumbUrl(item: UploadItem): string | null {
  if (!item.thumbnail_url) return null;
  return cache.get(item.upload_id + ":" + (item.updated_at || "")) || null;
}

export function fetchThumb(item: UploadItem): Promise<string | null> {
  if (!item.thumbnail_url) return Promise.resolve(null);
  const key = item.upload_id + ":" + (item.updated_at || "");
  const hit = cache.get(key);
  if (hit) return Promise.resolve(hit);
  const inFlight = pending.get(key);
  if (inFlight) return inFlight;
  const url = item.thumbnail_url;
  const p = apiBlob(url)
    .then((blob) => {
      const obj = URL.createObjectURL(blob);
      cache.set(key, obj);
      return obj;
    })
    .catch(() => null)
    .finally(() => {
      pending.delete(key);
    });
  pending.set(key, p);
  return p;
}

/** Drop cached thumbnails for videos no longer in the list. */
export function pruneThumbs(items: UploadItem[]): void {
  const live = new Set(items.map((i) => i.upload_id + ":" + (i.updated_at || "")));
  for (const [key, obj] of cache) {
    if (!live.has(key)) {
      URL.revokeObjectURL(obj);
      cache.delete(key);
    }
  }
}
