import { category, type FileKind } from "./file-order.ts";
import { projectFiles, supportedPath } from "./import.ts";

export const limits = { count: 200, bytes: 650_000, single: 100_000 };
export type Candidate = { file: File; path: string };
export type Inventory = {
  name: string;
  entries: Candidate[];
  folders: { path: string; count: number; bytes: number }[];
  large: string[];
  excluded: number;
  selected: Set<string>;
};

// Filenames, sizes and relative paths only. No file is opened to populate
// this picker, including when a folder is too large to import in full.
export function inventory(files: File[]): Inventory {
  const root = files[0]?.webkitRelativePath?.split("/")[0] || "";
  const entries: Candidate[] = [];
  const folders = new Map<string, { path: string; count: number; bytes: number }>();
  const large: string[] = [];
  const seen = new Set<string>();
  let excluded = 0;
  let bytes = 0;
  for (const file of files) {
    const location = file.webkitRelativePath || "";
    if (root ? !location.startsWith(root + "/") : !!location) throw new Error("Choose one root folder at a time.");
    const path = root ? location.slice(root.length + 1) : file.name;
    if (!supportedPath(path)) { excluded++; continue; }
    if (file.size > limits.single) { large.push(path); continue; }
    if (seen.has(path.toLowerCase())) throw new Error(`Duplicate file ${path}. Choose a folder to preserve subdirectories.`);
    seen.add(path.toLowerCase());
    entries.push({ path, file });
    bytes += file.size;
    const parts = path.split("/");
    parts.pop();
    let parent = "";
    for (const part of parts) {
      parent += part + "/";
      const group = folders.get(parent) || { path: parent, count: 0, bytes: 0 };
      group.count++;
      group.bytes += file.size;
      folders.set(parent, group);
    }
  }
  entries.sort((a, b) => a.path.localeCompare(b.path));
  const fits = entries.length <= limits.count && bytes <= limits.bytes;
  return {
    name: root || "Selected files", entries, large, excluded,
    selected: new Set(fits ? entries.map(entry => entry.path) : []),
    folders: Array.from(folders.values()).sort((a, b) => a.path.localeCompare(b.path)),
  };
}

export function matching(entries: Candidate[], prefix: string, search: string, kind: FileKind | "selection", selected: Set<string>) {
  const query = search.trim().toLowerCase();
  return entries.filter(({ path }) => path.startsWith(prefix) && path.toLowerCase().includes(query) &&
    (kind === "all" || (kind === "selection" ? selected.has(path) : category(path) === kind)));
}

export function folderOptions(groups: Inventory["folders"], prefix: string, query: string, limit = 250) {
  const term = query.toLowerCase().trim();
  const found = groups.length > limit && term ? groups.filter(folder => folder.path.toLowerCase().includes(term)) : groups;
  const rows = found.slice(0, limit);
  if (prefix && !rows.some(folder => folder.path === prefix)) {
    const group = groups.find(folder => folder.path === prefix);
    if (group) rows.unshift(group);
  }
  return { rows, more: found.length > limit };
}

export function selectionSize(entries: Candidate[], selected?: Set<string>) {
  const rows = selected ? entries.filter(item => selected.has(item.path)) : entries;
  const bytes = rows.reduce((n, item) => n + item.file.size, 0);
  return { bytes, count: rows.length, rows, fits: rows.length <= limits.count && bytes <= limits.bytes };
}

// Use names only. A selected package owns its tests, even inside a monorepo.
export function omittedConfig(entries: { path: string }[], selected: Set<string>) {
  const roots = new Map<string, string[]>();
  for (const { path } of entries) {
    const prefix = path.slice(0, path.lastIndexOf("/") + 1);
    if (projectFiles.includes(path.slice(prefix.length))) roots.set(prefix, [...(roots.get(prefix) || []), path]);
  }
  const missing = new Set<string>();
  for (const path of selected) {
    let end = path.lastIndexOf("/");
    while (true) {
      const files = roots.get(path.slice(0, end + 1));
      if (files) {
        for (const file of files) if (!selected.has(file)) missing.add(file);
        break;
      }
      if (end === -1) break;
      end = path.lastIndexOf("/", end - 1);
    }
  }
  return [...missing].sort();
}

export function sizeLabel(bytes: number) {
  if (bytes >= 1_000_000) return (bytes / 1_000_000).toFixed(1) + " MB";
  return bytes >= 1000 ? Math.ceil(bytes / 1000) + " KB" : bytes + " B";
}
