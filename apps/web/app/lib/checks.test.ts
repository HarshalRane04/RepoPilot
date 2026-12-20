import test from "node:test";
import assert from "node:assert/strict";
import { commandResult, commandSummary, countSummary, failureExcerpts, setupAdvice, testCounts } from "./checks.ts";

test("pytest failure excerpts preserve the exact source line and capture the assertion before truncation", () => {
  const log = [
    "platform", "session info", "E      assert -10 == 0", "",
    "\u001b[31mFAILED test_pagination.py::test_page_count[0-10-0] - assert -10 == 0\u001b[0m",
    "FAILED test_pagination.py::test_page_count[1-10-1] - assert -9 == 1",
  ].join("\r\n");
  const [first, second, third] = failureExcerpts(log);
  assert.equal(first.text, "FAILED test_pagination.py::test_page_count[0-10-0] - assert -10 == 0");
  assert.equal(first.line, 5);
  assert.equal(log.slice(first.start, first.end), log.split("\n")[4]);
  assert.equal(second.line, 6);
  assert.equal(third.line, 3);
  assert.equal(failureExcerpts("no structured diagnostics\n").length, 0);
  assert.equal(commandSummary("exit_code=1"), "Exit code 1");
  assert.equal(commandSummary("Timed out"), "Timed out");
});

test("compiler and runner output expose bounded, deduplicated diagnostics", () => {
  for (const text of [
    "src/search.tsx(8,7): error TS2322: Type mismatch",
    "index.py:10: error: Missing return statement",
    "FAIL src/inbox.test.tsx",
    "ReferenceError: missing handler",
    "not ok 2 - expected empty result",
    "E   AssertionError: bad index",
    "npm error Missing script: test",
    "panic: runtime error",
    "main.go:3: error: missing package",
    "src/main.py:5:3: F821 Undefined name",
  ]) {
    assert.deepEqual(failureExcerpts(`other output\n${text}\n${text}`).map(item => item.text), [text]);
  }
  assert.equal(failureExcerpts("a".repeat(100000) + "\nError: failed").at(0)?.line, 2);
  assert.equal(failureExcerpts("Error: " + "a".repeat(90000)).length, 0);
  const long = Array.from({ length: 50 }, (_, i) => "FAILED test_" + i + " " + "x".repeat(300));
  const excerpts = failureExcerpts(long.join("\n"));
  assert.equal(excerpts.length, 4);
  assert.ok(excerpts.every(item => item.text.length <= 231));
});


test("test counts come from a terminal runner summary and never infer the cause", () => {
  assert.equal(testCounts("x\n========== 3 failed, 4 passed in 0.02s ==========\n"), "3 failed, 4 passed");
  assert.equal(testCounts("7 passed in 0.03s"), "7 passed");
  assert.equal(testCounts("output\n# tests 3\n# suites 1\n# pass 2\n# fail 1\n# cancelled 0\n# skipped 0\n"), "2 passed, 1 failed");
  assert.equal(testCounts("message\n# pass 2\n# fail 1"), null);
  const tap = "# tests 2\n# suites 0\n# pass 1\n# fail 0\n# cancelled 0\n# skipped 0\n# todo 1\n# duration_ms 98.1\n";
  assert.equal(countSummary("npm test", tap), "1 passed, 0 failed, 1 todo");
  assert.equal(countSummary("python -m pytest", "", "10 passed in 0.1s"), "10 passed");
  assert.equal(countSummary("npm test", tap + "another unrelated command\n"), "Test count unavailable");
  assert.equal(countSummary("npm test"), "Test count unavailable");
  assert.equal(countSummary("ruff check .", "Done"), null);
  assert.equal(testCounts("3 passed in 0.1s\nMore after"), null);
  assert.match(commandResult("passed", "failed"), /Only the patch failed/);
  assert.match(commandResult("failed", "failed"), /whether the failures match/);
  assert.match(commandResult("failed", "passed"), /failed on the original/);
  assert.equal(commandResult("blocked", "passed"), "Comparison incomplete.");
});


test("many failing test parameters leave room for setup errors and fixture guidance", () => {
  const errors = [
    "length_error = (", "E   fixture 'version' not found", ...Array.from({ length: 22 }, (_, i) =>
      `FAILED tests/test_numbers.py::test_integer[${i}] - AssertionError`),
    "FAILED tests/test_replace.py::test_version", "ERROR tests/test_main.py::test_dict",
  ].join("\n");
  const lines = failureExcerpts(errors).map(row => row.text);
  assert.deepEqual(lines, ["E   fixture 'version' not found", "ERROR tests/test_main.py::test_dict",
    "FAILED tests/test_numbers.py::test_integer[0] - AssertionError", "FAILED tests/test_replace.py::test_version"]);
  assert.deepEqual(failureExcerpts("length_error = (\n"), []);
  assert.match(setupAdvice("python -m pytest", errors), /conftest\.py/);
  assert.match(setupAdvice("pytest", "ERROR collecting tests/test.py"), /collection/);
  assert.match(setupAdvice("pytest", "ModuleNotFoundError: No module named app"), /module/);
  assert.equal(setupAdvice("npm test", errors), "");
});
