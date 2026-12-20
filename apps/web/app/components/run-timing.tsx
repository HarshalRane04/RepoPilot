import type { Timeline } from "../../lib/api";
import { duration } from "../lib/workspace";
import { lanes, runTiming, type Lane } from "../lib/agents";

export function RunTiming({ timeline, now, active, focus, choose }: {
  timeline: Timeline; now: number; active: boolean; focus?: Lane; choose: (lane?: Lane) => void;
}) {
  const timing = runTiming(timeline.events, now, active);
  if (!timing) return null;
  const toggle = (lane: Lane) => choose(lane === focus ? undefined : lane);
  return <div className="run-timing" role="group" aria-label="Filter activity by run stage">
    <div className="spread"><h3>Worker time by stage</h3>
      <code aria-live="off">{duration(timing.elapsed)} {timing.current ? "elapsed" : "total"}</code></div>
    <div className="timing-line" aria-hidden>
      {timing.spans.map((span, index) => <span key={index} data-lane={span.lane}
        title={span.lane + " · " + duration(span.end - span.start)}
        data-dim={!!focus && focus !== span.lane}
        className={timing.current && index === timing.spans.length - 1 ? "moving" : ""}
        style={{ flexGrow: span.end - span.start }} />)}
    </div>
    <div className="lane-buttons">
      {lanes.map(lane => timing.totals[lane] != null &&
        <button key={lane} data-lane={lane} aria-pressed={focus === lane} onClick={() => toggle(lane)}
          title={`Filter ${lane.toLowerCase()} events`}>
          <i className="dot" />{lane === "Review" ? "Prepare review" : lane} <code>{duration(timing.totals[lane])}</code>
        </button>)}
    </div>
  </div>;
}
