// These are excerpts, never a source of pass/fail status. Keep offsets into
// the captured log so every line can be inspected in context.
export type LogExcerpt = { start: number; end: number; line: number; text: string };

const namedFailure = /^(?:FAILED |ERROR (?:collecting |\S+::)|FAIL\s|[×✖●]\s|not ok \d+|--- FAIL: |(?:.*\.(?:py|[cm]?[jt]sx?|rs|go|java))(?::\d+(?::\d+)?|\(\d+,\d+\))[: ]+.*(?:error|[A-Z]+\d{2,}))/i;
const reason = /^(?:E\s+(?:assert\b|\w*(?:Error|Exception)\b)|[\w.]*?(?:Error|Exception|InvalidOperation)(?::|$)|(?:expected|received|actual|error TS\d+|fatal|panic|npm (?:error|ERR!))[:\s]|(?:\S+):\d+(?::\d+)?:\s*(?:\w*(?:Error|Exception)|[A-Z]+\d{2,}))/i;
const fixture = /^E\s+fixture \S+ not found/i;
const location = /^(?:-->\s+|File ".+", line \d+|(?:at )?\S+\.\w+:\d+(?::\d+)?\b)/;

export function failureExcerpts(log: string): LogExcerpt[] {
  const groups: LogExcerpt[][] = [[], [], []];
  const seen = new Set<string>();
  // Timeout logs can be long. Scan the tail, starting on a whole line.
  const start = log.length > 64_000 ? log.indexOf("\n", log.length - 64_000) + 1 : 0;
  if (log.length > 64_000 && !start) return [];
  let line = 1;
  for (let i = 0; i < start; i++) if (log[i] === "\n") line++;
  let offset = start;
  for (const raw of log.slice(start).split("\n")) {
    const plain = raw.slice(0, 500).replace(/\x1b\[[0-9;]*m/g, "").trim();
    const text = plain.length > 230 ? plain.slice(0, 230) + "…" : plain;
    const group = namedFailure.test(plain) ? 0 : reason.test(plain) || fixture.test(plain) ? 1 : location.test(plain) ? 2 : -1;
    if (group >= 0 && !seen.has(text)) {
      groups[group].push({ start: offset, end: offset + raw.length, line, text });
      seen.add(text);
    }
    line++;
    offset += raw.length + 1;
  }
  // Prefer the tool's own summary. Add context when it only names a file
  // (e.g. Jest's FAIL) or omits the corresponding assertion.
  const examples = groups.flat();
  if (examples.length <= 4) return examples;
  const picks = new Set<LogExcerpt>();
  for (const kind of [fixture, /^ERROR /, /^FAILED /]) {
    const item = examples.find(row => kind.test(row.text));
    if (item) picks.add(item);
  }
  const groupKey = (item: LogExcerpt) => item.text.startsWith("FAILED ") ? item.text.split("[", 1)[0] : item.text;
  const covered = new Set([...picks].map(groupKey));
  for (const item of examples) {
    if (picks.size >= 4) break;
    const key = groupKey(item);
    if (!covered.has(key)) {
      picks.add(item);
      covered.add(key);
    }
  }
  return [...new Set([...picks, ...examples])].slice(0, 4);
}

export function setupAdvice(command: string, output: string) {
  if (!/^(?:python3? -m )?pytest(?: |$)/.test(command)) return "";
  if (/^\s*E\s+fixture \S+ not found/im.test(output)) {
    return "pytest could not find a fixture. Check that the snapshot includes conftest.py, its local helpers and any required plugins.";
  }
  if (/^ERROR (?:collecting |\S+::)/m.test(output)) {
    return "pytest reported setup, collection or teardown errors. Check imported files, conftest.py and project dependencies before editing the code.";
  }
  if (/\bModuleNotFoundError:/.test(output)) return "A module was missing. Check your source selection and test dependencies.";
  return "";
}

export function commandSummary(summary?: string | null) {
  const exit = summary?.match(/^exit_code=(-?\d+)$/);
  if (!exit) return summary;
  return "Exit code " + exit[1];
}


// Capture the runner's final summary, independently of the exit status. A
// count alone can't establish whether the suites covered the same cases.
export function testCounts(output: string): string | null {
  const tail = output.slice(-1500).replace(/\x1b\[[0-9;]*m/g, "").trim();
  const pytest = /(?:^|\n)=*\s*((?:\d+ (?:failed|passed|skipped|errors?|warnings?|xfailed|xpassed|deselected)(?:, )?)+) in [\d.]+s(?: \([\d:]+\))?\s*=*$/.exec(tail);
  if (pytest) return pytest[1];
  const tap = tail.match(/^# tests \d+\r?\n# suites \d+\r?\n# pass (\d+)\r?\n# fail (\d+)(?:\r?\n# cancelled (\d+))?(?:\r?\n# skipped (\d+))?(?:\r?\n# todo (\d+))?(?:\r?\n# duration_ms [\d.]+)?$/m);
  if (!tap || !tail.endsWith(tap[0])) return null;
  return [tap[1] + " passed", tap[2] + " failed", Number(tap[3]) ? tap[3] + " cancelled" : "",
    Number(tap[4]) ? tap[4] + " skipped" : "", Number(tap[5]) ? tap[5] + " todo" : ""].filter(Boolean).join(", ");
}

export function countSummary(command: string, stdout = "", stderr = "") {
  if (!/^(?:(?:python3? -m )?pytest(?: |$)|(?:p?npm) (?:run )?test$)/.test(command)) return null;
  return testCounts(stdout) || testCounts(stderr) || "Test count unavailable";
}

export function commandResult(original: string, patch: string) {
  if (original === "passed" && patch === "failed") return "Only the patch failed this check. Inspect the changed code and tests.";
  if (original === "failed" && patch === "passed") return "The command failed on the original and passed on this patch.";
  if (original === "failed" && patch === "failed") return "Both versions failed. Compare the logs to see whether the failures match.";
  if (original === "passed" && patch === "passed") return "The command passed on both versions.";
  return "Comparison incomplete.";
}
