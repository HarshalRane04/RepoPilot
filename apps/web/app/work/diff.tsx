import { PatchDiff } from "@pierre/diffs/react";
import type { DiffLineEventBaseProps, DiffLineAnnotation } from "@pierre/diffs";
import { MessageSquare, X } from "lucide-react";
import { useCallback, useEffect, useMemo, useRef, useState, type FormEvent } from "react";
import { useWorkspace } from "../data";
import { Button, IconButton } from "../components/ui";
import { hunkRanges, inHunk, isSameLine, lineName, lineNotes, withLineNote, type Line, type Side } from "../lib/line-notes";

type Props = {
  patch: string;
  wrap: boolean;
  mode: "split" | "unified";
  picker: boolean;
  closePicker: () => void;
  personal?: {
    editable: boolean;
    pending: boolean;
    value: string;
    dirty: boolean;
    edit: (value: string) => void;
    save: () => void;
  };
};

export default function Diff({ patch, mode, wrap, personal, picker, closePicker }: Props) {
  const { theme } = useWorkspace();
  const [selected, select] = useState<Line>();
  const ranges = useMemo(() => hunkRanges(patch), [patch]);
  const notes = useMemo(() => lineNotes(personal?.value || "", ranges), [personal?.value, ranges]);
  const canEdit = personal?.editable;
  const choose = useCallback(({ annotationSide: side, lineNumber }: DiffLineEventBaseProps) => {
    if (inHunk(ranges, { side, lineNumber })) select({ side, lineNumber });
  }, [ranges]);
  const options = useMemo(() => ({
    diffStyle: mode,
    disableFileHeader: true,
    lineDiffType: "word" as const,
    diffIndicators: "classic" as const,
    overflow: wrap ? "wrap" as const : "scroll" as const,
    hunkSeparators: "metadata" as const,
    themeType: theme,
    onLineNumberClick: canEdit ? choose : undefined,
  }), [canEdit, choose, mode, theme, wrap]);
  const active = canEdit ? selected : undefined;
  // IDs stay stable while typing. Annotation content is updated independently
  // so the diff renderer doesn't replace the editor on every keystroke.
  const keys = notes.map(lineName).join("|");
  const annotations = useMemo<DiffLineAnnotation[]>(() => {
    const result: Line[] = notes.map(({ side, lineNumber }) => ({ side, lineNumber }));
    if (active && !result.some(line => isSameLine(line, active))) result.push(active);
    return result;
  }, [keys, active]);
  return <>
    {picker && canEdit && <LinePicker ranges={ranges} choose={line => { select(line); closePicker(); }} close={closePicker} />}
    <PatchDiff patch={patch} options={options} disableWorkerPool className="pierre"
      lineAnnotations={annotations} renderAnnotation={line => {
        if (!personal) return null;
        const text = notes.find(n => isSameLine(n, line))?.text ?? "";
        if (isSameLine(line, active)) return <InlineNote line={line} text={text} note={personal} close={() => select(undefined)} />;
        return <button className="line-preview" disabled={!personal.editable} onClick={() => select(line)}>
          <MessageSquare size={13} /><span>{lineName(line)}</span>{text}
        </button>;
      }} />
  </>;
}

function LinePicker({ ranges, choose, close }: {
  ranges: ReturnType<typeof hunkRanges>; choose: (line: Line) => void; close: () => void;
}) {
  const [side, changeSide] = useState<Side>(ranges[0]?.side || "additions");
  const [number, changeNumber] = useState(String(ranges[0]?.start ?? ""));
  const line = { side, lineNumber: Number(number) };
  const valid = /^\d+$/.test(number) && inHunk(ranges, line);
  return <form className="line-picker" onSubmit={event => { event.preventDefault(); if (valid) choose(line); }}
    onKeyDown={e => { if (e.key === "Escape") close(); }}>
    <select aria-label="Version for line note" value={side} onChange={e => {
      const next = e.target.value as Side;
      changeSide(next);
      changeNumber(String(ranges.find(r => r.side === next)?.start ?? ""));
    }}>
      <option value="additions" disabled={!ranges.some(r => r.side === "additions")}>New</option>
      <option value="deletions" disabled={!ranges.some(r => r.side === "deletions")}>Original</option>
    </select>
    <input autoFocus aria-label="Line number" inputMode="numeric" maxLength={10} value={number}
      onChange={e => changeNumber(e.target.value)} onFocus={e => e.currentTarget.select()} />
    <Button type="submit" disabled={!valid}>Add note</Button>
    <IconButton icon={X} label="Close line picker" onClick={close} />
    <small>{valid ? "Or select a line number in the diff." : "Choose a line shown in the diff."}</small>
  </form>;
}

function InlineNote({ line, text, note, close }: {
  line: Line; text: string; note: NonNullable<Props["personal"]>; close: () => void;
}) {
  const input = useRef<HTMLInputElement>(null);
  const label = lineName(line);
  const remaining = 4000 - withLineNote(note.value, line, "x").length + 1;
  useEffect(() => {
    input.current?.focus({ preventScroll: true });
    input.current?.closest("form")?.scrollIntoView({ block: "nearest" });
  }, []);
  function submit(event: FormEvent) {
    event.preventDefault();
    if (note.pending || !note.dirty) return;
    note.save();
    close();
  }
  return <form className="line-editor" onSubmit={submit} onKeyDown={event => { if (event.key === "Escape") close(); }}>
    <header><MessageSquare size={13} /><strong>{label}</strong> Private file note
      <IconButton label="Close line note" icon={X} onClick={close} /></header>
    <input ref={input} aria-label={"Note on " + label} value={text} maxLength={Math.max(0, remaining)} readOnly={note.pending}
      placeholder="What needs attention here?" onChange={e => note.edit(withLineNote(note.value, line, e.target.value))} />
    <footer><small>{remaining <= text.length ? "File note limit reached" : "Only in RepoPilot"}</small>
      <Button type="submit" disabled={!note.dirty || note.pending}>{note.value.trim() ? "Save file note" : "Clear note"}</Button>
    </footer>
  </form>;
}
