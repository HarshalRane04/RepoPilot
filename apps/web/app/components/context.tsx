import { ChevronRight, FileCode2 } from "lucide-react";
import type { SourceContext } from "../../lib/api";
import { sourceLink } from "../lib/source";
import { Badge, CopyButton } from "./ui";

export function SourceResults({ context, openFirst = false, snapshot }: { context: SourceContext; openFirst?: boolean; snapshot?: string }) {
  return <div className="source-results">
    {!context.chunks?.length && <p className="quiet">No matching source. Try a file path or a function name.</p>}
    {context.chunks?.map((chunk, i) => {
      const ref = `${chunk.file_path}:${chunk.start_line}-${chunk.end_line}`;
      return <details key={ref + "-" + i} className="disclosure" open={openFirst && i === 0 || undefined}>
        <summary><ChevronRight size={14} /><FileCode2 size={15} /><code>{ref}</code>
          {chunk.freshness?.stale && <Badge tone="warning">Out of date</Badge>}
        </summary>
        <div className="snippet">
          {chunk.selection_reason && <p className="quiet">{chunk.selection_reason}</p>}
          <pre tabIndex={0}>{chunk.text}</pre>
          <div className="actions">
            {snapshot && !chunk.freshness?.stale && <a className="btn" href={sourceLink(snapshot, { path: chunk.file_path, line: chunk.start_line })}>
              Open file</a>}
            <CopyButton value={ref} label="Copy reference" />
          </div>
        </div>
      </details>;
    })}
  </div>;
}
