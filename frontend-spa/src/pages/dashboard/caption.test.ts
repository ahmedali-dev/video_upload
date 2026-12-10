import { describe, expect, it } from "vitest";
import { CAPTION_MAX, captionHasVars, renderCaption } from "./caption";

// Mirrors tests/test_caption_template.py::test_render_caption — the SPA
// preview must render exactly what the server renders per job.
describe("renderCaption", () => {
  it("passes null and empty through", () => {
    expect(renderCaption(null, { name: "Sultan", filename: "clip.mp4" })).toBeNull();
    expect(renderCaption("", { name: "Sultan", filename: "clip.mp4" })).toBe("");
  });

  it("fills {name} and {filename}", () => {
    expect(
      renderCaption("Hi {name}, see {filename}", { name: "Sultan", filename: "clip.mp4" }),
    ).toBe("Hi Sultan, see clip.mp4");
  });

  it("renders a missing name empty", () => {
    expect(renderCaption("Hi {name}", { name: null, filename: "clip.mp4" })).toBe("Hi ");
  });

  it("renders {price} empty (no stored price)", () => {
    expect(renderCaption("Price: {price}", { name: "Sultan", filename: "clip.mp4" })).toBe(
      "Price: ",
    );
  });

  it("leaves plain text and unknown variables untouched", () => {
    expect(renderCaption("plain text", { name: "Sultan", filename: "clip.mp4" })).toBe(
      "plain text",
    );
    expect(renderCaption("keep {other} as is", { name: "Sultan", filename: "clip.mp4" })).toBe(
      "keep {other} as is",
    );
  });

  it("replaces every occurrence and keeps Arabic text intact", () => {
    expect(
      renderCaption("مرحباً {name}، {filename} لك يا {name}", {
        name: "أحمد",
        filename: "فيلا.mp4",
      }),
    ).toBe("مرحباً أحمد، فيلا.mp4 لك يا أحمد");
  });
});

describe("caption cap", () => {
  it("is 1024, matching the server limit", () => {
    expect(CAPTION_MAX).toBe(1024);
  });

  it("captionHasVars detects the three template variables only", () => {
    expect(captionHasVars("Hi {name}")).toBe(true);
    expect(captionHasVars("{filename}")).toBe(true);
    expect(captionHasVars("{price}")).toBe(true);
    expect(captionHasVars("plain {other} text")).toBe(false);
    expect(captionHasVars("")).toBe(false);
  });
});
