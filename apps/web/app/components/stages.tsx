import { ArrowRight, Check, Circle, CornerUpRight, CircleDot, Minus, X } from "lucide-react";
import type { Task } from "../../lib/api";
import { phases, stageStates } from "../lib/stages";
import { linkToTask, type TaskTab } from "../lib/workspace";
import { Spinner } from "./ui";

export function Stages({ task, compact = false, link, approvedAt }: {
  task: Task; compact?: boolean; link?: (to: TaskTab) => string; approvedAt?: string | null;
}) {
  const status = stageStates(task, approvedAt);
  return <ol className={`stages${compact ? " small-stages" : ""}`} aria-label="Run stages">
    {phases.map((phase, i) => {
      const state = status[i];
      const title = `${phase.label} · ${state === "unknown" ? "no event recorded" : state === "observed" ? "recorded" : state}`;
      const icon = state === "active" ? <Spinner /> : state === "failed" ? <X /> : state === "stopped" ? <Minus />
        : state === "superseded" ? <CornerUpRight />
        : state === "waiting" ? <ArrowRight /> : state === "complete" ? <Check /> : state === "observed" ? <CircleDot /> : <Circle />;
      return <li key={phase.label} className={state}>
        <a aria-label={title} href={link ? link(phase.tab) : linkToTask(task, phase.tab)} title={title}>
          <span className="stage-dot">{icon}</span><span className="stage-name">{phase.label}</span>
        </a>
      </li>;
    })}
  </ol>;
}
