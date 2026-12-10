// Caption templating, mirrored from the server's render_caption
// (app/main.py): the dispatcher sends the raw template and the server
// renders it per job at send time — {name} is the saved contact's name
// for the recipient, {filename} the file being sent, {price} has no
// stored source so it renders empty, anything else in braces is left
// untouched. The mirror exists so the dispatcher can preview exactly
// what the first recipient will get; the server stays authoritative.

/** WhatsApp caption cap, enforced by the server (422 above it). */
export const CAPTION_MAX = 1024;

export function renderCaption(
  caption: string | null,
  vars: { name: string | null; filename: string },
): string | null {
  if (!caption) return caption;
  return caption
    .replaceAll("{name}", vars.name || "")
    .replaceAll("{filename}", vars.filename || "")
    .replaceAll("{price}", "");
}

export function captionHasVars(caption: string): boolean {
  return (
    caption.includes("{name}") ||
    caption.includes("{filename}") ||
    caption.includes("{price}")
  );
}
