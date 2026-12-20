import type { SourceFile } from "../../lib/api.ts";
import { supportedPath, validChecks } from "./import.ts";
import { readValue } from "./workspace.ts";

export type BufferDraft = { edits: Record<string, string>; requestId: string; title: string; command: string; additional?: string[]; explicitCommand?: boolean; selected?: string };
export type SourceRef = { path: string; line: number };

export function editorKey(username: string, index?: string | null, plan?: string, hash?: string) {
  return ["pilot.buffer", username, index, plan, hash].filter(Boolean).join(".");
}

export function restoreEdits(key: string): BufferDraft | null {
  try {
    const saved = JSON.parse(readValue(key, true) || "null");
    if (saved?.edits && !Array.isArray(saved.edits) && typeof saved.edits === "object" &&
        Object.keys(saved.edits).length <= 5 && typeof saved.title === "string" &&
        (saved.additional === undefined || Array.isArray(saved.additional)) &&
        (validChecks([saved.command, ...(saved.additional || [])]) || (!saved.command && !saved.additional?.length)) &&
        typeof saved.requestId === "string" && Object.entries(saved.edits).every(([path, body]) =>
          typeof body === "string" && supportedPath(path))) return saved;
  } catch { /* Ignore an unreadable local buffer. */ }
  return null;
}

export function sourceLink(id: string, ref?: SourceRef) {
  const params = new URLSearchParams({ tab: "files" });
  if (ref) {
    params.set("path", ref.path);
    params.set("line", String(ref.line));
  }
  return "#repositories/" + id + "?" + params;
}

export function sourceRef(params: URLSearchParams): SourceRef | undefined {
  const path = params.get("path");
  const line = Number(params.get("line"));
  if (path && supportedPath(path) && Number.isSafeInteger(line) && line > 0) return { path, line };
}

// A test can print arbitrary output. Keep these as navigation hints that
// resolve against this exact copy. Never follow a URI or guess by basename.
export function checkReferences(output: string, directory?: string): SourceRef[] {
  const result: SourceRef[] = [];
  const prefix = directory && directory !== "." ? directory.replace(/\/$/, "") + "/" : "";
  for (const raw of output.slice(-64_000).split("\n")) {
    const text = raw.slice(0, 600).replace(/\x1b\[[0-9;]*m/g, "").trim();
    const match = /^File "([^"]+)", line (\d+)\b/.exec(text)
      ?? /^(?:at (?:.*? \()?)?((?:file:\/\/)?[^:]+?\.\w+):(\d+)\b/.exec(text)
      ?? /^(.+?\.(?:[jt]sx?|[cm][jt]s))\((\d+),\d+\):/.exec(text);
    if (!match) continue;
    const source = match[1].replace(/^file:\/\//, "");
    const base = /^\/tmp\/repopilot-check-[\w-]+\/source\//;
    const path = base.test(source) ? source.replace(base, "") : prefix + source.replace(/^\.\//, "");
    const line = Number(match[2]);
    if (!supportedPath(path) || !Number.isSafeInteger(line) || line < 1 || line > 100001) continue;
    if (!result.some(ref => ref.path === path && ref.line === line)) result.push({ path, line });
    if (result.length === 16) break;
  }
  return result;
}

export function resolveRef(ref: SourceRef, files: SourceFile[], edits: Record<string, string>) {
  const source = Object.hasOwn(edits, ref.path) ? edits[ref.path] : files.find(file => file.path === ref.path)?.content;
  return typeof source === "string" && ref.line > 0 && ref.line <= source.split("\n").length;
}

export function editorLineEnding(source: string) {
  return source.includes("\r\n") && !/(^|[^\r])\n/.test(source) ? "\r\n" : "\n";
}
