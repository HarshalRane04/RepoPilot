import { noteDrafts } from "./review.ts";
import { plain, type Tone } from "./workspace.ts";

export type SavedPull = {
  id: string; url: string; access: "public" | "installation"; fetched_at: string; version: number;
  title: string; author: string; repository: string; number: number; state: "open" | "draft" | "closed" | "merged";
  head: string; base: string; head_ref: string; base_ref: string;
  previous_head: string | null; previous_base: string | null; changed: number; removed: string[];
  file_count: number; viewed_count: number; additions: number; deletions: number;
  missing_diffs?: number; recovered_diffs?: number; masked_diffs?: number;
  check_count: number; failed: number; succeeded: number; warnings: string[];
};
export type PullFile = {
  path: string; previous: string | null; additions: number; deletions: number; fingerprint: string;
  recovered?: boolean; patch: string | null; warning: string | null; status: string; change: "updated" | "new" | null;
};
export type PullProgress = {
  version: number; viewed: string[];
  notes: { path: string; text: string; head: string; fingerprint: string }[];
};
export type PullDetail = SavedPull & PullProgress & {
  description?: string | null; description_truncated?: boolean;
  files: PullFile[];
  checks: { name: string; status: string; source: "checks" | "statuses"; run_id: string | null }[];
};
export type ReadingList = { items: SavedPull[]; limit: number };

// A pasted GitHub URL is an identifier. Strip tracking parameters and anchors
// before suggesting it, and require an explicit open before making a request.
export function pullFromInput(value: string): string {
  const match = value.trim().match(/^https:\/\/github\.com\/([a-z0-9-]+)\/([\w.-]+)\/pull\/([1-9]\d{0,9})(?:\/(?:files|commits|changes|checks)?)?(?:[?#]\S*)?$/i);
  return match && ![".", ".."].includes(match[2]) ? `https://github.com/${match[1]}/${match[2]}/pull/${match[3]}` : "";
}

export function savedLink(id: string, section = "changes") {
  return "#pull-requests?" + new URLSearchParams({ saved: id, section });
}

export function snapshotChecks(row: SavedPull): { label: string; tone: Tone } {
  if (row.failed) return { label: `${row.failed} failed or stopped`, tone: "danger" };
  if (row.warnings.length) return { label: row.check_count ? "Partial results" : "Unavailable", tone: "warning" };
  if (!row.check_count) return { label: "No checks reported", tone: "muted" };
  return { label: `${row.succeeded}/${row.check_count} passed`, tone: row.succeeded === row.check_count ? "positive" : "info" };
}

export function fileDiff(file: PullFile) {
  if (!file.patch) return undefined;
  const name = (s: string) => /[ "\\]/.test(s) ? JSON.stringify(s) : s;
  const original = name("a/" + (file.previous ?? file.path));
  const next = name("b/" + file.path);
  const from = file.status === "added" ? "/dev/null" : original;
  const to = file.status === "removed" ? "/dev/null" : next;
  return `diff --git ${original} ${next}\n--- ${from}\n+++ ${to}\n${file.patch}\n`;
}

export function pullDrafts(user: string, pull: PullDetail) {
  const notes = new Map(pull.notes.map(n => [n.path, n.text]));
  return noteDrafts(`${user}.pull.${pull.id}.${pull.head}.${pull.base}`, pull.files, path => notes.get(path) ?? "");
}

export function currentNotes(pull: PullDetail) {
  const files = new Map(pull.files.map(f => [f.path, f.fingerprint]));
  return pull.notes.filter(note => files.get(note.path) === note.fingerprint);
}

export function feedback(pull: PullDetail) {
  // Copy only current, explicitly saved notes. Format paths and notes as literal text.
  const literal = (value: string) => value.split(/\r?\n/).map(line => "    " + line).join("\n");
  return [
    `Review of ${pull.repository}#${pull.number} at ${pull.head}`, "",
    ...currentNotes(pull).flatMap(note => [literal(note.path), "", literal(note.text), ""]),
  ].join("\n");
}

export function pullStatus(value: string): { tone: Tone; label: string } {
  if (["failure", "error", "cancelled", "stale", "timed_out", "action_required", "startup_failure"].includes(value)) {
    return { tone: "danger", label: plain(value) };
  }
  if (value === "success") return { tone: "positive", label: "Passed" };
  if (["queued", "waiting", "pending", "in_progress", "requested"].includes(value)) return { tone: "info", label: plain(value) };
  return { tone: "muted", label: plain(value) };
}
