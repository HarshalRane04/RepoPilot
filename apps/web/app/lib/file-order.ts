export type ReviewFile = {
  path: string; additions: number; deletions: number; change?: string | null; change_type?: string;
  patch?: string | null; warning?: string | null; recovered?: boolean;
};

export const categories = {
  source: "Source", tests: "Tests", config: "Config", docs: "Docs", locks: "Lockfiles", other: "Other",
} as const;
export type Category = keyof typeof categories;
export type FileKind = Category | "all";
export type FileFilter = "all" | "unviewed" | "changes" | "missing" | "masked" | "recovered";
export const orders = {
  original: "Original order", source: "Source first", tests: "Tests first", largest: "Largest first", smallest: "Smallest first",
} as const;
export type FileOrder = keyof typeof orders;

// Hints for navigating a change, never used to infer validation or risk.
export function category(path: string): Category {
  const name = path.split("/").at(-1)!.toLowerCase();
  if (/(?:\.lockb?|\.lockfile)$/.test(name) ||
    /^(?:package-lock\.json|npm-shrinkwrap\.json|pnpm-lock\.yaml|go\.sum|packages\.lock\.json|deno\.lock)$/.test(name)) return "locks";
  if (/(?:^|\/)(?:__tests__|__snapshots__|tests?|specs?|e2e|cypress|fixtures)\//i.test(path) ||
    /^(?:test_|conftest\.py$)|[._-](?:test|spec)s?\./.test(name) || /Tests?\.(?:java|kt|cs|swift)$/.test(path)) return "tests";
  if (/(?:^|\/)(?:docs?|documentation)\//i.test(path) ||
    /\.(?:md|mdx|rst|adoc)$|^(?:readme|license|changelog|changes|contributing|authors|notice)(?:\.|$)/.test(name)) return "docs";
  if (/^(?:dockerfile|makefile|gemfile|procfile|jenkinsfile|\.gitignore|\.editorconfig|go\.mod|requirements.*\.txt)$/.test(name)
    || /\.(?:toml|ya?ml|jsonc?|ini|cfg|conf|properties|plist|gradle|csproj|props)$|\.(?:config|rc)\./.test(name)
    || path.startsWith(".github/")) return "config";
  if (/\.(?:[cm]?[jt]sx?|pyi?|rb|rs|go|php|cs|cpp|cxx|cc|[ch]|hpp|swift|java|scala|kt|lua|dart|vue|svelte|html?|[ms]?css|less|sass|xml|sql|sh|bash|ps1|exs?|clj|hs|fsx?|mm?|r|proto|graphql|gradle\.kts)$/.test(name)) return "source";
  return "other";
}

export function lines(file: ReviewFile) { return file.additions + file.deletions; }

export function diffIssue(file: ReviewFile) {
  if (file.patch === null || file.patch === "") return "missing";
  return file.warning ? "masked" : undefined;
}

export function breakdown(files: ReviewFile[]) {
  const groups = (Object.keys(categories) as Category[]).map(key => ({ key, files: 0, lines: 0 }));
  const byType = new Map(groups.map(group => [group.key, group]));
  const recovered: ReviewFile[] = [];
  const gaps = { missing: [] as ReviewFile[], masked: [] as ReviewFile[] };
  let total = 0;
  for (const file of files) {
    total += lines(file);
    const group = byType.get(category(file.path))!;
    group.files++;
    group.lines += lines(file);
    const issue = diffIssue(file);
    if (issue) gaps[issue].push(file);
    else if (file.recovered) recovered.push(file);
  }
  return { groups: groups.filter(group => group.files > 0), gaps, total, recovered };
}

export type FileQuery = { type: FileKind; group: FileFilter; filter: string; order: FileOrder };
export const allFiles: FileQuery = { type: "all", group: "all", filter: "", order: "original" };

export function visibleFiles<T extends ReviewFile>(files: T[], viewed: string[], { type, group, filter, order }: FileQuery) {
  const search = filter.trim().toLowerCase();
  const read = new Set(viewed);
  const matches = files.filter(f => {
    if (!f.path.toLowerCase().includes(search) || (type !== "all" && category(f.path) !== type)) return false;
    if (group === "unviewed") return !read.has(f.path);
    if (group === "changes") return !!f.change;
    if (group === "recovered") return !!f.recovered && !diffIssue(f);
    return group === "all" || diffIssue(f) === group;
  });
  if (order === "largest") return matches.sort((a, b) => lines(b) - lines(a));
  if (order === "smallest") return matches.sort((a, b) => lines(a) - lines(b));
  if (order === "source" || order === "tests") {
    const priority = (f: ReviewFile) => Number(category(f.path) === order);
    return matches.sort((a, b) => priority(b) - priority(a));
  }
  return matches;
}

export function reopenFiles<T extends ReviewFile>(files: T[], viewed: string[], saved: string | null, path?: string | null) {
  const target = path && files.find(f => f.path === path);
  if (target) return { query: allFiles, path: target.path };
  if (saved) {
    try {
      const { query, path } = JSON.parse(saved);
      if (query && typeof query.filter === "string" && query.filter.length <= 240 &&
        (query.type === "all" || Object.hasOwn(categories, query.type)) &&
        ["all", "unviewed", "changes", "missing", "masked", "recovered"].includes(query.group) && Object.hasOwn(orders, query.order)) {
        const matches = visibleFiles(files, viewed, query);
        if (matches.length) return { query: query as FileQuery, path: (matches.find(f => f.path === path) || matches[0]).path };
      }
    } catch { /* A stale tab preference cannot prevent review. */ }
  }
  return { query: allFiles, path: (files.find(file => !viewed.includes(file.path)) ?? files[0]).path };
}
