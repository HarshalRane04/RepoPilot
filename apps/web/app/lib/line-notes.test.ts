import assert from "node:assert/strict";
import test from "node:test";
import { hunkRanges, inHunk, lineNotes, withLineNote } from "./line-notes.ts";

const ranges = hunkRanges("@@ -6,7 +6,7 @@\n@@ -43 +43,2 @@ def utc():\n@@ -97 +98,0 @@");
const old = { side: "deletions", lineNumber: 9 } as const;
const added = { side: "additions", lineNumber: 9 } as const;

test("original and new line numbers share a file note without overwriting each other", () => {
  const first = "One overall comment";
  const withOld = withLineNote(first, old, "Compare the old import");
  const both = withLineNote(withOld, added, "Verify minimum version");
  assert.deepEqual(lineNotes(both, ranges), [{ ...old, text: "Compare the old import" }, { ...added, text: "Verify minimum version" }]);
  assert.equal(withLineNote(both, added, ""), withOld);
  assert.equal(withLineNote(withOld, old, ""), first);
  assert.equal(withLineNote(both, old, "Replaced"), "One overall comment\n[Original L9] Replaced\n[New L9] Verify minimum version");
  assert.equal(withLineNote("", old, ""), "");
  assert.equal(withLineNote("", old, "One\n[New L9] more"), "[Original L9] One [New L9] more");
});

test("annotation ranges handle omitted lengths, inserted and deleted lines without filling in unshown source", () => {
  const checks = (line: number, before: boolean, after: boolean) => {
    assert.equal(inHunk(ranges, { ...old, lineNumber: line }), before);
    assert.equal(inHunk(ranges, { ...added, lineNumber: line }), after);
  };
  checks(0, false, false);
  checks(6, true, true);
  checks(9, true, true);
  checks(12, true, true);
  checks(13, false, false);
  checks(25, false, false);
  checks(43, true, true);
  checks(44, false, true);
  checks(97, true, false);
  checks(98, false, false);
  assert.deepEqual(hunkRanges("@@ -0,0 +1,1 @@\n+test"), [{ side: "additions", start: 1, end: 1 }]);
  assert.deepEqual(lineNotes("[New L25] Outside\n[New L9] First\n[New L9] More", ranges), [{ ...added, text: "First" }]);
  assert.deepEqual(lineNotes("[New L9] Outside", []), []);
});
