import assert from "node:assert/strict";
import test from "node:test";
import { allFiles, breakdown, category, orders, reopenFiles, visibleFiles, type FileOrder } from "./file-order.ts";

const files = [
  { path: "docs/start.md", additions: 1, deletions: 1 },
  { path: "tests/test_utc.py", additions: 3, deletions: 5, change: "updated" },
  { path: "app/time.py", additions: 3, deletions: 5, patch: "masked", warning: "masked" },
  { path: ".github/workflows/tests.yaml", additions: 1, deletions: 0 },
  { path: "uv.lock", additions: 40, deletions: 389, warning: "not supplied", patch: null },
  { path: "assets/brand.svg", additions: 0, deletions: 0, patch: null },
];

test("the line chart accounts for every file, including renames with zero churn and incomplete patches", () => {
  const overview = breakdown(files);
  assert.deepEqual(overview.groups.map(g => g.lines), [8, 8, 1, 2, 429, 0]);
  assert.equal(overview.groups.reduce((n, g) => n + g.files, 0), 6);
  assert.deepEqual(overview.gaps.missing, files.slice(4));
  assert.deepEqual(overview.gaps.masked, [files[2]]);
  const filled = files.map((item, i) => i === 4 ? { ...item, patch: "@@ ...", recovered: true, warning: null } : item);
  assert.deepEqual(breakdown(filled).recovered, [filled[4]]);
  assert.deepEqual(visibleFiles(filled, [], { ...allFiles, group: "recovered" }), [filled[4]]);
  assert.equal(overview.total, 448);
  for (const path of ["cmd/server_test.go", "src/Dialog.test.tsx", "TrackerTests.swift", "spec/lib.rb", "Tests/a.rs"])
    assert.equal(category(path), "tests");
  for (const path of ["go.sum", "src/Cargo.lock", "web/package-lock.json", "packages/pnpm-lock.yaml"])
    assert.equal(category(path), "locks");
  assert.equal(category("src/testament.ts"), "source");
  assert.equal(category("pyproject.toml"), "config");
});

test("order is stable, separate from the original patch order and compatible with unviewed, filename and missing filters", () => {
  const iterate = (order: FileOrder) => visibleFiles(files, [], { ...allFiles, order });
  const before = structuredClone(files);
  for (const order of Object.keys(orders) as FileOrder[]) assert.deepEqual(new Set(iterate(order)), new Set(files));
  assert.equal(iterate("source")[0], files[2]);
  assert.equal(iterate("tests")[0], files[1]);
  assert.deepEqual(iterate("largest").slice(0, 3), [files[4], files[1], files[2]]);
  assert.equal(iterate("smallest")[0], files[5]);
  assert.deepEqual(visibleFiles(files, [files[1].path], {
    ...allFiles, group: "unviewed", type: "source", filter: "TIME",
  }), [files[2]]);
  assert.deepEqual(visibleFiles(files, [], { ...allFiles, group: "changes" }), [files[1]]);
  assert.deepEqual(visibleFiles(files, [], { ...allFiles, group: "masked" }), [files[2]]);
  assert.deepEqual(visibleFiles(files, [], { ...allFiles, group: "missing" }), files.slice(4));
  assert.deepEqual(files, before);
});

test("the selected file reopens on the same revision but a direct note link takes priority", () => {
  const query = { ...allFiles, order: "largest", group: "unviewed" };
  const saved = JSON.stringify({ query, path: files[1].path });
  assert.deepEqual(reopenFiles(files, [], saved), JSON.parse(saved));
  assert.equal(reopenFiles(files, [files[1].path], saved).path, files[4].path);
  assert.equal(reopenFiles(files, [], saved, files[0].path).path, files[0].path);
  for (const stale of [null, "{", JSON.stringify({ query: { ...query, order: "__proto__" } })])
    assert.equal(reopenFiles(files, [files[0].path], stale).path, files[1].path);
});
