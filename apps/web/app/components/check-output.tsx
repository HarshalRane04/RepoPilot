import { useEffect, useMemo, useRef, useState } from "react";
import { ChevronRight } from "lucide-react";
import { failureExcerpts, type LogExcerpt } from "../lib/checks";
import { CopyButton } from "./ui";

export function CheckOutput({ output, failed, command, digest }: {
  output: string; failed: boolean; command: string; digest?: string;
}) {
  const lines = useMemo(() => failed ? failureExcerpts(output) : [], [output, failed]);
  const [selected, select] = useState<LogExcerpt>();
  const [open, setOpen] = useState(false);
  const mark = useRef<HTMLElement>(null);
  useEffect(() => {
    if (selected && open) {
      mark.current?.focus({ preventScroll: true });
      mark.current?.scrollIntoView({ block: "nearest" });
    }
  }, [selected, open]);
  if (!lines.length) return <pre tabIndex={0}>{output || "No output captured."}</pre>;
  const copy = [command + (digest ? " · " + digest : ""), ...lines.map(item => item.text)].join("\n");
  return <div className="log-review">
    <div className="spread"><h3>Failure excerpts</h3><CopyButton label="Copy failure" value={copy} /></div>
    <div className="log-excerpts">
      {lines.map(item => <button key={item.line} onClick={() => {
        select({ ...item });
        setOpen(true);
      }} title={`Show line ${item.line} in output`}>
        <span className="mono">L{item.line}</span><code>{item.text}</code><ChevronRight size={14} />
      </button>)}
    </div>
    <button className="text-link" aria-expanded={open} onClick={() => setOpen(!open)}>
      <ChevronRight size={14} className={open ? "turn" : ""} />{open ? "Hide output" : "Show captured output"}
    </button>
    {open && <pre tabIndex={0}>{selected ? <>{output.slice(0, selected.start)}<mark tabIndex={-1} ref={mark}>
      {output.slice(selected.start, selected.end)}</mark>{output.slice(selected.end)}</> : output}</pre>}
  </div>;
}
