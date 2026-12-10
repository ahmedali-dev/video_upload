import { describe, expect, it } from "vitest";
import { DEFAULT_TEMPLATE, ttFmtDate, ttRenderName, ttSafeFilename } from "./naming";

describe("ttRenderName (naming-template preview)", () => {
  it("renders the default template", () => {
    expect(
      ttRenderName(DEFAULT_TEMPLATE, {
        username: "real.estate3938",
        date: "20261210",
        index: 3,
        videoId: "123",
        title: "بيت العمر",
      }),
    ).toBe("real.estate3938_20261210_3");
  });

  it("substitutes every variable, {n} aliasing {index}", () => {
    expect(
      ttRenderName("{username}-{date}-{index}-{n}-{id}-{title}", {
        username: "u",
        date: "20240102",
        index: 7,
        videoId: "42",
        title: "Hello World",
      }),
    ).toBe("u-20240102-7-7-42-Hello_World");
  });

  it("passes Arabic titles through unmangled", () => {
    expect(
      ttRenderName("{title}", { title: "دور ونص للبيع ٤٥٦", videoId: "9" }),
    ).toBe("دور_ونص_للبيع_٤٥٦");
  });

  it("falls back to the video id when the render is empty or just 'video'", () => {
    expect(ttRenderName("", { videoId: "777" })).toBe("777");
    expect(ttRenderName("{title}", { title: "///", videoId: "777" })).toBe("777");
  });

  it("cleans slashes and unsafe characters like the server", () => {
    expect(ttSafeFilename("a/b\\c:d*e?f")).toBe("c_d_e_f");
    expect(ttRenderName("{title}", { title: "a/b", videoId: "1" })).toBe("a_b");
  });
});

describe("ttFmtDate", () => {
  it("formats YYYYMMDD and passes anything else through", () => {
    expect(ttFmtDate("20261210")).toBe("2026-12-10");
    expect(ttFmtDate("")).toBe("");
    expect(ttFmtDate(null)).toBe("");
    expect(ttFmtDate("soon")).toBe("soon");
  });
});
