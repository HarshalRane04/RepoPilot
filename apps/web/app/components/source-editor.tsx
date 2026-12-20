import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { Search } from "lucide-react";
import { editorLineEnding, type SourceRef } from "../lib/source";
import type { mountSource } from "./mirror";

type Props = {
  path: string; text: string; onEdit: (next: string) => void; readOnly: boolean;
  jump?: SourceRef; status: string;
};

// The editor is loaded only after opening source. Keep the ordinary text
// field as a fallback when an offline browser cannot fetch the chunk.
export function SourceEditor({ path, text, onEdit, readOnly, jump, status }: Props) {
  const host = useRef<HTMLDivElement>(null);
  const mirror = useRef<ReturnType<typeof mountSource> | null>(null);
  const [position, setPosition] = useState([1, 1]);
  const [state, setState] = useState<"opening" | "ready" | "plain">("opening");
  const edit = useRef(onEdit);
  const eol = useRef(editorLineEnding(text)).current;
  const update = (value: string) => edit.current(eol === "\r\n" ? value.replaceAll("\n", eol) : value);
  useLayoutEffect(() => {
    edit.current = onEdit;
    mirror.current?.sync(text, readOnly);
  }, [onEdit, readOnly, text, state]);
  // One view per file. Typing, saving and changing permissions must leave
  // selection and undo history intact.
  useEffect(() => {
    let closed = false;
    import("./mirror").then(({ mountSource }) => {
      if (!host.current || closed) return;
      mirror.current = mountSource(host.current, path, text, readOnly, update,
        (line, col) => setPosition([line, col]));
      setState("ready");
    }).catch(() => { if (!closed) setState("plain"); });
    return () => { closed = true; mirror.current?.destroy(); mirror.current = null; };
  }, [path]);
  useEffect(() => {
    if (state === "ready" && jump?.path === path) mirror.current?.go(jump.line);
  }, [jump, path, state]);

  return <>
    {state === "plain" ? <textarea wrap="soft" spellCheck={false} autoCorrect="off" className="code-editor"
      aria-label={"Source for " + path} readOnly={readOnly} value={text} onChange={event => update(event.target.value)} /> :
      <div className="source-code" ref={host} aria-busy={state === "opening"} />}
    <div className="editor-state">
      {state === "ready" ? <div className="editor-controls">
        <button type="button" onClick={() => mirror.current?.line()} title="Go to line" aria-label="Go to line">
          Ln {position[0]}, Col {position[1]}</button>
        <button type="button" onClick={() => mirror.current?.find()} title="Find in file" aria-label="Find in file">
          <Search size={13} /></button>
        <small>{eol === "\r\n" ? "CRLF" : "LF"}</small>
      </div> : <small>{state === "plain" ? "Plain text" : "Opening editor…"}</small>}
      <small>{status}</small>
    </div>
  </>;
}
