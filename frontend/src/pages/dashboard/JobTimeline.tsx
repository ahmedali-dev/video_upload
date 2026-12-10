import type { QueueJob, TimelineEntry } from "../../api/client";
import type { Translate } from "../../i18n/strings";
import { stageText } from "./helpers";

// Per-stage timeline under the queue progress cell: waiting → checking →
// converting → uploading/fetching → sending → done, each with its real
// duration. The legacy dashboard only ever showed the current stage in
// one line; the server has carried job.timeline since v32, so the SPA
// shows the stages (the one-line text stays in the Timeline column).
// Pre-v32 finished jobs have no timeline — fall back to their timings
// ({check, convert, send} seconds). A queued/cancelled job's synthesized
// waiting-only timeline renders nothing: its position is already shown.

interface StageRow {
  stage: string;
  seconds: number | null;
  current: boolean;
}

function rowsFromTimeline(entries: TimelineEntry[]): StageRow[] {
  return entries.map((e) => ({
    stage: e.stage,
    seconds: e.finished_at
      ? Math.max(0, (new Date(e.finished_at).getTime() - new Date(e.started_at).getTime()) / 1000)
      : null,
    current: e.finished_at === null,
  }));
}

const TIMING_STAGES: Array<[string, string]> = [
  ["check", "checking"],
  ["convert", "converting"],
  ["send", "sending"],
];

export function timelineRows(job: QueueJob): StageRow[] {
  const entries = job.progress?.timeline || job.timeline;
  if (entries && entries.length > 1) return rowsFromTimeline(entries);
  if (job.timings) {
    const rows = TIMING_STAGES.filter(([k]) => job.timings?.[k] !== undefined).map(
      ([k, stage]) => ({
        stage,
        seconds: job.timings?.[k] ?? null,
        current: false,
      }),
    );
    if (rows.length) return rows;
  }
  return [];
}

export function JobTimeline(props: { job: QueueJob; t: Translate }) {
  const rows = timelineRows(props.job);
  if (!rows.length) return null;
  const { t } = props;
  return (
    <ol className="job-timeline">
      {rows.map((row, i) => (
        <li key={i} className={row.current ? "current" : undefined}>
          <span className="tl-stage">
            {row.stage === "waiting" ? t("tq_queued") : stageText(t, row.stage)}
          </span>
          <span className="tl-dur">
            {row.seconds !== null ? t("sec", { n: String(Math.round(row.seconds)) }) : "…"}
          </span>
        </li>
      ))}
    </ol>
  );
}
