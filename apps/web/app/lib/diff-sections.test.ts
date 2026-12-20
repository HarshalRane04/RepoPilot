import assert from "node:assert/strict";
import test from "node:test";
import { indexDiff, matchingSections } from "./diff-sections.ts";
import { hunkRanges, inHunk } from "./line-notes.ts";

const header = "diff --git a/file b/file\n--- a/file\n+++ b/file\n";
const insert = "@@ -0,0 +1,2 @@\n+Example\n+@@ -1 +1 @@\n";
const edit = "@@ -50 +52 @@ function example() {\n-original\n+edit[value]\n";
const remove = "@@ -142 +143,0 @@\n-end\n\\ No newline at end of file";

test("section slicing preserves file headers, missing trailing newlines and absolute positions for notes", () => {
  const patch = header + insert + edit + remove;
  const result = indexDiff(patch);
  assert.equal(result.header, header);
  assert.deepEqual(result.sections.map(s => s.text), [insert, edit, remove]);
  assert.equal(result.header + result.sections.map(s => s.text).join(""), patch);
  assert.deepEqual(result.sections.map(s => s.label), [
    "L1 · Example", "L52 · function example() {", "Original L142 · end",
  ]);
  const ranges = hunkRanges(result.header + result.sections[1].text);
  assert.ok(inHunk(ranges, { side: "additions", lineNumber: 52 }));
  assert.ok(inHunk(ranges, { side: "deletions", lineNumber: 50 }));
  assert.ok(!inHunk(ranges, { side: "additions", lineNumber: 1 }));
});

test("search is literal and checks the entire section, with original indexes after filtering", () => {
  const { sections } = indexDiff(header + insert + edit + remove);
  assert.deepEqual(matchingSections(sections, "EXAMPLE").map(s => s.index), [0, 1]);
  assert.deepEqual(matchingSections(sections, " [VaLue] ").map(s => s.index), [1]);
  assert.deepEqual(matchingSections(sections, "^.*$"), []);
  assert.equal(matchingSections(sections, " "), sections);
});

test("plain text, multi-file fallbacks and single sections never get a misleading section selector", () => {
  assert.deepEqual(indexDiff(header + insert + header + edit).sections, []);
  assert.deepEqual(indexDiff("diff not provided").sections, []);
  assert.deepEqual(indexDiff(header + remove).sections, []);
  assert.equal(indexDiff(header + insert + edit).wide, false);
  assert.equal(indexDiff(header + insert + "+" + "x".repeat(300)).wide, true);
});
