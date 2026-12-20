import { useState } from "react";
import { ClipboardList, ExternalLink, MessageSquareText } from "lucide-react";
import type { IssueResponse, Review } from "../../lib/api";
import { Badge, Button, CopyButton, Dialog } from "../components/ui";
import { SourceIcon } from "../components/report-link";
import { handoff } from "../lib/review";
import { names, reportSource } from "../lib/reports";
import { statusUpdate } from "../lib/status-update";

export function ShareUpdate({ issue, review }: { issue: IssueResponse; review: Review }) {
  const [kind, show] = useState<"short" | "review" | null>(null);
  const report = reportSource(issue.reference_url);
  const text = kind === "review" ? handoff(issue, review) : kind === "short" ? statusUpdate(issue, review) : "";
  return <>
    <Button icon={MessageSquareText} onClick={() => show("short")}>Prepare update</Button>
    {kind && <Dialog title="Prepare an update" close={() => show(null)} className="status-dialog">
      <div className="spread">
        <div className="filters" role="group" aria-label="Update format">
          <button aria-pressed={kind === "short"} onClick={() => show("short")}>Team update</button>
          <button aria-pressed={kind === "review"} onClick={() => show("review")}>Review details</button>
        </div>
        <Badge><ClipboardList size={13} /> Clipboard only</Badge>
      </div>
      <pre tabIndex={0}>{text}</pre>
      <p className="quiet">{kind === "short" ?
        "Ready to paste in a thread or ticket. Source code, logs, paths and personal notes stay out." :
        "Includes the task title, repository, file paths, commands and identifiers. Check before sharing."}</p>
      <div className="spread">
        {report && <a className="text-link" href={report.url} target="_blank" rel="noreferrer">
          <SourceIcon provider={report.provider} />Open in {names[report.provider]} <ExternalLink size={14} />
        </a>}
        <div className="flex-spacer" />
        <CopyButton key={text} label={kind === "short" ? "Copy update" : "Copy handoff"} value={text} />
      </div>
    </Dialog>}
  </>;
}
