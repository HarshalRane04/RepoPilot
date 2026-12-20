import type { PackagePreview, Project, SourceFile } from "../../lib/api.ts";

export const checks = ["pytest", "python -m pytest", "npm test", "npm run lint", "npm run typecheck", "ruff check .", "mypy ."];
export const projectFiles = ["package.json", "pyproject.toml", "requirements.txt", "setup.cfg", "pytest.ini", "pytest.toml", "tox.ini", "go.mod"];
const allowedSources = /\.(go|java|jsx?|json|md|[cm][jt]s|py|rs|toml|tsx?|txt|ya?ml)$/i;
const excluded = new Set(["__pycache__", "build", "coverage", "dist", "htmlcov", "node_modules", "out", "secrets", "target", "vendor", "venv"]);
const sensitive = /(^|[._-])(credentials?|private[_-]?key|secrets?|tokens?|service[_-]?account)([._-]|$)/i;
const suspicious = /(?:glpat-|sntry[a-z]_|ATAT|lin_api_|xox[baprs]-)[a-z0-9_.=+\/\-]{8,}|ghp_[a-z0-9_]{20,}|github_pat_[a-z0-9_]{20,}|AKIA[a-z0-9]{16}|sk-[a-z0-9_-]{13,}|-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----|["']?(?:api[_-]?key|password|secret|token|authorization|private[_-]?key)["']?\s*(?:=|:\s*["'])\s*[^\s,;]+/i;
export const byteSize = (value: string) => new TextEncoder().encode(value).length;

export function supportedPath(path: string) {
  const parts = path.toLowerCase().split("/");
  const name = parts.at(-1) || "";
  return path.length <= 240 && parts.length <= 30 && /^[a-z0-9_@+()[\] .\-/]+$/i.test(path) &&
    !parts.some(p => !p || p.startsWith(".") || p.endsWith(".") || p.trim() !== p || excluded.has(p)) &&
    !sensitive.test(name) && !/\.(gen|generated|min|pb)\./.test(name) &&
    (allowedSources.test(name) || projectFiles.includes(path.split("/").at(-1) || ""));
}

// Mirror the CLI and API exclusions without changing any exported source bytes.
function scanInput(path: string, content: string) {
  if (!path.toLowerCase().endsWith(".py")) return content;
  return content.replace(/^([ \t]*(?:(?:async[ \t]+)?def[ \t]+\w+\([^\n#]*?[(, \t]))token(?=[ \t]*=[ \t]*["'](?:dev|alpha|beta|pre|rc|post|build)["'][ \t]*[,)])|^([ \t]*(?:if|elif|while|assert)[ \t]+)token(?=[ \t]*==[ \t]*(?:""|'')[ \t]*(?:[:#]|$))|^([ \t]*)((?:\w+_)?)token(?=[ \t]*=[ \t]*str\(\4token\)[ \t]*(?:#|$))/gm, "$1$2$3$4label");
}

function checkedFiles(value: unknown, limit = 200): SourceFile[] {
  if (!Array.isArray(value) || !value.length || value.length > limit) throw new Error(`Choose 1–${limit} supported files.`);
  const seen = new Set<string>();
  const directories = new Set<string>();
  let total = 0;
  return value.map(file => {
    if (typeof file?.content !== "string" || typeof file.path !== "string" || !supportedPath(file.path))
      throw new Error("Only supported, visible source paths are allowed. Check the file selection.");
    const key: string = file.path.toLowerCase();
    if (seen.has(key)) throw new Error(`Duplicate file ${file.path}. Choose a folder to preserve subdirectories.`);
    const parts = key.split("/");
    const parents = parts.slice(0, -1).map((_, i) => parts.slice(0, i + 1).join("/"));
    if (directories.has(key) || parents.some(p => seen.has(p))) throw new Error(`A file conflicts with a folder at ${file.path}.`);
    for (const parent of parents) directories.add(parent);
    seen.add(key);
    const bytes = byteSize(file.content);
    total += bytes;
    if (bytes > 100_000 || total > 650_000) throw new Error("Choose up to 100 KB per file and 650 KB in total.");
    if (/[\0\u202a-\u202e\u2066-\u2069]/.test(file.content) || suspicious.test(scanInput(file.path, file.content)))
      throw new Error(`Check ${file.path} for credentials, binary data or hidden control characters.`);
    return { path: file.path, content: file.content };
  });
}

export function parseProject(json: string): Project {
  let parsed;
  try { parsed = JSON.parse(json); } catch { throw new Error("Choose a valid RepoPilot JSON export."); }
  if (typeof parsed?.name !== "string") throw new Error("This export has no project name.");
  const result: Project = { name: parsed.name, files: checkedFiles(parsed.files) };
  if (parsed.base_sha !== undefined) {
    if (typeof parsed.base_sha !== "string" || !/^([a-f0-9]{40}|[a-f0-9]{64})$/.test(parsed.base_sha)) throw new Error("Invalid base revision.");
    result.base_sha = parsed.base_sha;
  }
  if (parsed.worktree_paths !== undefined) {
    const paths = parsed.worktree_paths;
    const files = new Set(result.files.map(file => file.path));
    if (!result.base_sha || parsed.proposal || !Array.isArray(paths) || !paths.length ||
      paths.length !== new Set(paths).size || !paths.every(path => files.has(path))) {
      throw new Error("Working-copy changes must belong to the selected source and Git revision.");
    }
    result.worktree_paths = paths;
  }
  if (parsed.proposal) {
    const { title, command, additional_commands = [], added_paths = [], head_sha, excluded_changes, checkout, untracked_paths = [], omitted_untracked, omitted_manifests } = parsed.proposal;
    if (typeof title !== "string" || title.trim().length < 4 || title.length > 180 || !checks.includes(command))
      throw new Error("Provide a change title and a supported check command.");
    if (!Array.isArray(additional_commands) || !validChecks([command, ...additional_commands]))
      throw new Error("Choose one to three different checks. Both pytest forms run the same command.");
    const files = checkedFiles(parsed.proposal.files, 5);
    if (proposedCheck(result.files, files).ambiguous) throw new Error("Select one project per review so the check covers its files.");
    if (!Array.isArray(added_paths) || added_paths.length > files.length || new Set(added_paths).size !== added_paths.length ||
        added_paths.some(name => !files.some(file => file.path === name))) throw new Error("Check the list of new files.");
    if (head_sha !== undefined && (typeof head_sha !== "string" || !result.base_sha || !/^([a-f0-9]{40}|[a-f0-9]{64})$/.test(head_sha)))
      throw new Error("Invalid branch revision.");
    if (excluded_changes !== undefined && (!Number.isSafeInteger(excluded_changes) || excluded_changes < 0))
      throw new Error("Invalid excluded file count.");
    if (checkout !== undefined && (!result.base_sha || head_sha || (checkout !== "staged" && checkout !== "worktree")))
      throw new Error("Choose a working tree or staged export with a base revision.");
    if (omitted_manifests !== undefined && (!Number.isSafeInteger(omitted_manifests) || omitted_manifests < 0 || omitted_manifests > 1600))
      throw new Error("Invalid omitted configuration count.");
    if (omitted_untracked !== undefined && (!Number.isSafeInteger(omitted_untracked) || omitted_untracked < 0))
      throw new Error("Invalid omitted file count.");
    if (!Array.isArray(untracked_paths) || untracked_paths.length > added_paths.length ||
        ((omitted_untracked || untracked_paths.length) && checkout !== "worktree") ||
        new Set(untracked_paths).size !== untracked_paths.length || untracked_paths.some(name => !added_paths.includes(name)))
      throw new Error("Only new files in a working tree can be marked as untracked.");
    const updated = new Map(result.files.map(file => [file.path, file]));
    for (const edit of files) {
      const before = updated.get(edit.path);
      if (added_paths.includes(edit.path) !== !before || before?.content === edit.content)
        throw new Error(`Check the new or modified file ${edit.path} against the original source.`);
      updated.set(edit.path, edit);
    }
    checkedFiles([...updated.values()]);
    result.proposal = { title, command, files, ...(additional_commands.length && { additional_commands }), ...(added_paths.length && { added_paths }),
      ...(head_sha && { head_sha }), ...(excluded_changes && { excluded_changes }), ...(checkout && { checkout }),
      ...(omitted_manifests && { omitted_manifests }), ...(untracked_paths.length && { untracked_paths }), ...(omitted_untracked && { omitted_untracked }) };
  }
  if (parsed.git_links !== undefined) {
    const links = parsed.git_links;
    const changed = new Set([...(result.worktree_paths ?? []), ...(result.proposal?.files.map(file => file.path) ?? [])]);
    const original = new Map(result.files.map(file => [file.path, file.content]));
    if (!result.base_sha || !links || typeof links !== "object" || Array.isArray(links) || Object.keys(links).length > 12 ||
      Object.entries(links).some(([path, target]) => typeof target !== "string" || Object.hasOwn(links, target) ||
        changed.has(path) || changed.has(target) || !original.has(path) || original.get(path) !== original.get(target))) {
      throw new Error("Git link copies and their targets must match and stay read-only.");
    }
    if (Object.keys(links).length) result.git_links = links;
  }
  if (parsed.omitted_config_count !== undefined) {
    const count = parsed.omitted_config_count;
    if (!Number.isSafeInteger(count) || count < 0 || count > 1_000_000) throw new Error("Invalid count of excluded configuration files.");
    result.omitted_config_count = count;
  }
  // Never import a trust flag, request identifier, endpoint or extra fields from disk.
  return result;
}

async function decode(file: File) {
  try { return new TextDecoder("utf-8", { fatal: true, ignoreBOM: true }).decode(await file.arrayBuffer()); }
  catch { throw new Error(`Could not read ${file.name} as UTF-8.`); }
}

export async function readSelection(selection: File[], manifest: boolean) {
  if (!selection.length) throw new Error("Choose a file to import.");
  if (manifest) {
    if (selection.length !== 1 || selection[0].size > 1_000_000) throw new Error("Choose one JSON export under 1 MB.");
    return { project: parseProject(await decode(selection[0])), skipped: 0 };
  }
  const root = selection[0].webkitRelativePath?.split("/")[0] || "";
  if (selection.some(file => root ? !file.webkitRelativePath?.startsWith(root + "/") : !!file.webkitRelativePath))
    throw new Error("Choose one root folder at a time.");
  const name = root || selection[0].name.replace(/\.[^.]+$/, "");
  const selected = selection.map(f => ({ f, path: root ? f.webkitRelativePath.slice(root.length + 1) : f.name }))
    .filter(item => supportedPath(item.path));
  const large = selected.find(item => item.f.size > 100_000);
  if (large) throw new Error(`${large.path} exceeds the 100 KB file limit.`);
  if (selected.length > 200 || selected.reduce((n, item) => n + item.f.size, 0) > 650_000)
    throw new Error("Choose a smaller folder or use the CLI with --include. Limit 200 files and 650 KB in total.");
  const files = await Promise.all(selected.map(async ({ f, path }) => ({ path, content: await decode(f) })));
  return {
    project: { name: name.replace(/[^a-z0-9._-]/gi, "-").replace(/^[._-]+/, "").slice(0, 80), files: checkedFiles(files) } as Project,
    skipped: selection.length - files.length,
  };
}

// The server resolves this independently when it creates the approval.
function canonicalCheck(value: string) {
  return value === "python -m pytest" ? "pytest" : value;
}

export function sameChecks(left: string[], right: string[]) {
  return left.length === right.length && left.every((value, i) => canonicalCheck(value) === canonicalCheck(right[i]));
}

export function validChecks(values: string[]) {
  return values.length > 0 && values.length <= 3 && values.every(value => checks.includes(value)) &&
    new Set(values.map(canonicalCheck)).size === values.length;
}

const js = /\.(jsx?|tsx?|[cm][jt]s)$/i;
const native = /\.(go|java|rs)$/i;

export function checkWarnings(paths: string[], commands: string[]) {
  const messages: string[] = [];
  if (paths.some(path => native.test(path)))
    messages.push("The bundled runner lacks Go, Java and Rust. Use repository CI for native checks.");
  if (!commands.length) return messages;
  if (paths.some(path => /\.py$/i.test(path)) && !commands.some(value => /^(python3? -m pytest|pytest|ruff|mypy)\b/.test(value)))
    messages.push("Python files are in scope. Confirm the selected commands cover them or add a Python check.");
  if (paths.some(path => js.test(path)) && !commands.some(value => /^(npm|pnpm|node) /.test(value)))
    messages.push("JavaScript or TypeScript files are in scope. Check the package scripts for a suitable Node command.");
  return messages;
}

export function packagePreview(files: SourceFile[], edits: SourceFile[], directory: string, commands: string[]): PackagePreview | null {
  const events = npmEvents(commands);
  if (!events.length) return null;
  const path = directory === "." ? "package.json" : directory + "/package.json";
  const edit = edits.find(f => f.path === path);
  const text = (edit || files.find(f => f.path === path))?.content;
  const result: PackagePreview = { path, state: "missing", changed: !!edit, scripts: {} };
  if (text === undefined) return result;
  try {
    const manifest = JSON.parse(text.replace(/^\ufeff/, ""));
    if (!manifest || Array.isArray(manifest) || typeof manifest !== "object") return { ...result, state: "invalid" };
    const scripts = Object.hasOwn(manifest, "scripts") ? manifest.scripts : {};
    if (!scripts || typeof scripts !== "object" || Array.isArray(scripts)) return { ...result, state: "invalid" };
    for (const name of events) {
      for (const key of ["pre" + name, name, "post" + name]) {
        const script = scripts[key];
        if (typeof script === "string" && script.trim()) result.scripts[key] = script.length <= 500 ? script : null;
      }
    }
    return { ...result, state: "ready" };
  } catch {
    return { ...result, state: "invalid" };
  }
}

export function npmEvents(commands: string[]) {
  return commands.filter(command => command.startsWith("npm ")).map(command => command.split(" ").at(-1)!);
}

export function proposedCheck(files: SourceFile[], edits: SourceFile[]) {
  const names = new Set([...files, ...edits].map(file => file.path));
  const roots = new Set<string>();
  for (const { path } of edits) {
    const parts = path.split("/");
    parts.pop();
    while (parts.length && !projectFiles.some(name => names.has([...parts, name].join("/")))) parts.pop();
    roots.add(parts.join("/") || ".");
  }
  const directory = [...roots][0] || ".";
  const prefix = directory === "." ? "" : directory + "/";
  const commands: string[] = [];
  if (edits.some(f => /\.py$/i.test(f.path))) commands.push("pytest");
  if (edits.some(f => js.test(f.path))) commands.push("npm test");
  if (!commands.length && !edits.some(f => native.test(f.path))) {
    if (names.has(prefix + "package.json")) commands.push("npm test");
    else if (Array.from(names).some(name => /\.py$/i.test(name) || projectFiles.slice(1, -1).includes(name.split("/").at(-1)!)))
      commands.push("pytest");
  }
  return { directory, ambiguous: roots.size > 1, commands };
}
