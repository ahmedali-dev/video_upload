import type { ReactNode } from "react";
import { cssVar } from "./helpers";

// One stat card (the legacy Overview/Queue Stat, deduped). The meter
// width is a CSS variable set through CSSOM — no inline style prop, so
// the strict CSP (no unsafe-inline) holds.
export function Stat(props: {
  lbl: string;
  big: ReactNode;
  sub?: string;
  cls?: string;
  meter?: number;
}) {
  return (
    <div className="stat">
      <div className="lbl">{props.lbl}</div>
      <div className={"big" + (props.cls ? " " + props.cls : "")}>{props.big}</div>
      {props.sub != null ? <div className="sub2">{props.sub}</div> : null}
      {props.meter != null ? (
        <div className="meter">
          <i
            className={props.cls === "red" ? "red" : undefined}
            ref={cssVar("--w", Math.round(props.meter * 100) + "%")}
          />
        </div>
      ) : null}
    </div>
  );
}

export function SkelStat() {
  return (
    <div className="skel-stat" aria-hidden="true">
      <Skel w="40%" h={11} />
      <Skel w="58%" h={24} />
      <Skel w="78%" h={11} />
    </div>
  );
}

/** Skeleton bar; size via CSS variables (CSP-safe, no style prop). */
export function Skel(props: { w?: string; h?: number; className?: string }) {
  return (
    <div
      className={"skel" + (props.className ? " " + props.className : "")}
      aria-hidden="true"
      ref={(el) => {
        if (!el) return;
        if (props.w) el.style.setProperty("--skel-w", props.w);
        if (props.h) el.style.setProperty("--skel-h", props.h + "px");
      }}
    />
  );
}
