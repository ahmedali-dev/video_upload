import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import type { QueueJob } from "../../api/client";
import { tables } from "../../i18n/strings";
import type { Translate } from "../../i18n/strings";
import { JobTimeline, timelineRows } from "./JobTimeline";

const t: Translate = (key, vars) =>
  tables.en[key].replace(/\{(\w+)\}/g, (_, name: string) => vars?.[name] ?? "");

function job(overrides: Partial<QueueJob>): QueueJob {
  return {
    id: 7,
    batch_id: "b1",
    upload_id: "a".repeat(32),
    filename: "clip.mp4",
    media_kind: "video",
    to: "…6543",
    status: "sent",
    attempts: 1,
    error: null,
    unconfirmed: false,
    sent_as: "video",
    message_id: "m1",
    note: null,
    timings: null,
    created_at: "2026-12-10T10:00:00Z",
    finished_at: "2026-12-10T10:00:42Z",
    ...overrides,
  };
}

const timeline = [
  { stage: "waiting", started_at: "2026-12-10T10:00:00Z", finished_at: "2026-12-10T10:00:03Z" },
  { stage: "checking", started_at: "2026-12-10T10:00:03Z", finished_at: "2026-12-10T10:00:05Z" },
  { stage: "converting", started_at: "2026-12-10T10:00:05Z", finished_at: "2026-12-10T10:00:20Z" },
  { stage: "uploading", started_at: "2026-12-10T10:00:20Z", finished_at: "2026-12-10T10:00:38Z" },
  { stage: "sending", started_at: "2026-12-10T10:00:38Z", finished_at: "2026-12-10T10:00:42Z" },
  { stage: "done", started_at: "2026-12-10T10:00:42Z", finished_at: "2026-12-10T10:00:42Z" },
];

describe("JobTimeline", () => {
  it("renders every stage with its duration from job.timeline", () => {
    render(<JobTimeline job={job({ timeline })} t={t} />);
    expect(screen.getByText("Waiting")).toBeTruthy();
    expect(screen.getByText("Checking the number…")).toBeTruthy();
    expect(screen.getByText("Converting for WhatsApp…")).toBeTruthy();
    expect(screen.getByText("Uploading…")).toBeTruthy();
    expect(screen.getByText("Sending…")).toBeTruthy();
    expect(screen.getByText("3 s")).toBeTruthy(); // waiting
    expect(screen.getByText("15 s")).toBeTruthy(); // converting
    expect(screen.getByText("18 s")).toBeTruthy(); // uploading
    expect(screen.getByText("4 s")).toBeTruthy(); // sending
  });

  it("marks the in-flight stage current with no duration yet", () => {
    const sending = job({
      status: "sending",
      finished_at: null,
      progress: {
        stage: "converting",
        fraction: 0.5,
        done: 10,
        total: 20,
        timeline: [
          timeline[0] as (typeof timeline)[number],
          timeline[1] as (typeof timeline)[number],
          { stage: "converting", started_at: "2026-12-10T10:00:05Z", finished_at: null },
        ],
      },
    });
    const { container } = render(<JobTimeline job={sending} t={t} />);
    const current = container.querySelector("li.current");
    expect(current?.textContent).toContain("Converting for WhatsApp…");
    expect(current?.textContent).toContain("…");
  });

  it("falls back to timings for pre-v32 jobs with no timeline", () => {
    const old = job({ timings: { check: 2, convert: 12, send: 5 } });
    expect(timelineRows(old)).toEqual([
      { stage: "checking", seconds: 2, current: false },
      { stage: "converting", seconds: 12, current: false },
      { stage: "sending", seconds: 5, current: false },
    ]);
    render(<JobTimeline job={old} t={t} />);
    expect(screen.getByText("12 s")).toBeTruthy();
  });

  it("renders nothing for a queued job's waiting-only timeline", () => {
    const queued = job({
      status: "queued",
      position: 2,
      finished_at: null,
      timeline: [
        { stage: "waiting", started_at: "2026-12-10T10:00:00Z", finished_at: null },
      ],
    });
    expect(timelineRows(queued)).toEqual([]);
    const { container } = render(<JobTimeline job={queued} t={t} />);
    expect(container.querySelector(".job-timeline")).toBeNull();
  });
});
