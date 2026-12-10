import { describe, expect, it } from "vitest";
import { legacyHashTarget } from "./legacyHash";

describe("legacyHashTarget", () => {
  it("maps every legacy hash view to its route", () => {
    expect(legacyHashTarget("/dashboard", "#overview")).toBe("/dashboard");
    expect(legacyHashTarget("/dashboard", "#videos")).toBe("/dashboard/videos");
    expect(legacyHashTarget("/dashboard", "#queue")).toBe("/dashboard/queue");
    expect(legacyHashTarget("/dashboard", "#contacts")).toBe("/dashboard/contacts");
    expect(legacyHashTarget("/dashboard", "#thumbnails")).toBe("/dashboard/thumbnails");
    expect(legacyHashTarget("/dashboard", "#dispatcher")).toBe("/dashboard/dispatcher");
  });

  it("carries the hash query string over", () => {
    expect(legacyHashTarget("/dashboard", "#videos?status=complete&q=clip")).toBe(
      "/dashboard/videos?status=complete&q=clip",
    );
    expect(legacyHashTarget("/dashboard", "#queue?status=failed")).toBe(
      "/dashboard/queue?status=failed",
    );
  });

  it("ignores unknown hashes and other pages", () => {
    expect(legacyHashTarget("/dashboard", "")).toBeNull();
    expect(legacyHashTarget("/dashboard", "#")).toBeNull();
    expect(legacyHashTarget("/dashboard", "#bogus")).toBeNull();
    expect(legacyHashTarget("/upload", "#videos")).toBeNull();
    expect(legacyHashTarget("/dashboard/videos", "#queue")).toBeNull();
  });
});
