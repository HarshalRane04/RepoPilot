import assert from "node:assert/strict";
import test from "node:test";
import { checkReferences, editorLineEnding, resolveRef, sourceLink, sourceRef } from "./source.ts";
import { packagePreview, proposedCheck } from "./import.ts";
import { currentRoute } from "./workspace.ts";

test("source links encode supported names, reject invalid lines, and open the same repository", () => {
  const ref = { path: "src/hello + world/a[2].py", line: 17 };
  const route = currentRoute(sourceLink("project", ref));
  assert.equal(route.params.get("tab"), "files");
  assert.deepEqual(sourceRef(route.params), ref);
  for (const query of ["path=../x.py&line=2", "path=main.ts&line=-2", "path=bad.json&line=1.2", "path=file.py"])
    assert.equal(sourceRef(new URLSearchParams(query)), undefined);
});

test("only recognizable Python and JS locations are offered for the exact copy", () => {
  const log = [
    "    File \"/tmp/repopilot-check-4j_1/source/pkg/core.py\", line 2, in title",
    "\x1b[31mtests/test_core.py:7: AssertionError\x1b[0m",
    "tests/test_core.py:7: AssertionError",
    "  at parse (file:///tmp/repopilot-check-example/source/pkg/app.js:9:17)",
    "render.tsx(33,8): error TS2231: Missing type",
    "  at ./src/handler.ts:17:99",
    "  at http://foreign.invalid/entry.js:5:0",
    "  at /home/other/copy/main.js:3", "../core.py:33: SyntaxError", "x.ts:0",
    "  File \"/usr/lib/unittest.py\", line 90",
  ].join("\n");
  const refs = checkReferences(log, "pkg");
  assert.deepEqual(refs, [
    { path: "pkg/core.py", line: 2 }, { path: "pkg/tests/test_core.py", line: 7 },
    { path: "pkg/app.js", line: 9 }, { path: "pkg/render.tsx", line: 33 }, { path: "pkg/src/handler.ts", line: 17 },
  ]);
  const files = [{ path: "pkg/core.py", content: "one\ntwo" }];
  assert.ok(resolveRef(refs[0], files, {}));
  assert.ok(!resolveRef(refs[0], files, { "pkg/core.py": "one" }));
  assert.ok(!resolveRef(refs[0], [{ path: "core.py", content: "x\ny" }], {}));
  assert.ok(resolveRef(refs[2], files, { "pkg/app.js": "\n".repeat(9) }));
});

test("line breaks follow the source file, including CRLF", () => {
  assert.equal(editorLineEnding("one\r\ntwo\r\n"), "\r\n");
  assert.equal(editorLineEnding("one\n"), "\n");
  assert.equal(editorLineEnding(""), "\n");
});


test("the editor suggests the owning project's command and flags changes to two packages", () => {
  const source = (path: string) => ({ path, content: "" });
  const files = ["pyproject.toml", "web/package.json", "web/scripts/pyproject.toml"].map(source);
  assert.deepEqual(proposedCheck(files, [source("web/src/ui.ts")]), { commands: ["npm test"], directory: "web", ambiguous: false });
  assert.deepEqual(proposedCheck(files, [source("web/scripts/lint.py")]), { commands: ["pytest"], directory: "web/scripts", ambiguous: false });
  assert.ok(proposedCheck(files, [source("web/src/ui.ts"), source("test.py")]).ambiguous);
  assert.equal(proposedCheck(files, [source("README.md")]).directory, ".");
});

test("an investigation with no command cannot have a coverage mismatch", async () => {
  const { checkWarnings } = await import("./import.ts");
  assert.deepEqual(checkWarnings(["scripts/security_scanner_snapshot.py", "web/check.ts"], []), []);
  assert.match(checkWarnings(["service.go"], [])[0], /runner lacks Go/);
  assert.match(checkWarnings(["report.ts"], ["pytest"])[0], /Node command/);
  assert.deepEqual(checkWarnings(["scanner.py"], ["ruff check ."]), []);
});

test("mixed imports retain the ordered suite and reject aliases, duplicates and arbitrary commands", async () => {
  const { checkWarnings, sameChecks, parseProject } = await import("./import.ts");
  const files = ["package.json", "quote.py", "site.test.cjs"].map(path => ({ path, content: "original" }));
  const edits = files.slice(1).map(file => ({ ...file, content: "updated" }));
  assert.deepEqual(proposedCheck(files, edits.slice(0, 1)).commands, ["pytest"]);
  assert.deepEqual(proposedCheck(files, edits).commands, ["pytest", "npm test"]);
  assert.deepEqual(proposedCheck(files, [{ path: "service.go", content: "" }]).commands, []);
  assert.ok(sameChecks(["pytest", "npm test"], ["python -m pytest", "npm test"]));
  assert.ok(!sameChecks(["pytest", "npm test"], ["npm test", "pytest"]));
  assert.ok(!sameChecks(["pytest", "npm test"], ["pytest"]));
  assert.match(checkWarnings(["quote.py"], ["npm test"])[0], /Python/);
  assert.deepEqual(checkWarnings(["quote.py", "site.test.cjs"], ["pytest", "npm test"]), []);
  const load = (additional_commands: unknown) => parseProject(JSON.stringify({
    name: "dual", files, proposal: { title: "Repair price", command: "pytest", files: edits, additional_commands },
  }));
  assert.deepEqual(load(["npm test", "ruff check ."]).proposal?.additional_commands, ["npm test", "ruff check ."]);
  for (const invalid of [["pytest"], ["python -m pytest"], ["bad"], "npm test", ["npm test", "mypy .", "ruff check ."]])
    assert.throws(() => load(invalid));
});

test("script preview uses the edited package at the check root and only shows selected events", () => {
  const manifest = { path: "web/package.json", content: '{"scripts":{"test":"old"}}' };
  const edit = { ...manifest, content: JSON.stringify({ scripts: {
    test: "node --test", pretest: "setup", posttest: "teardown", lint: "lint", deploy: "not requested",
  } }) };
  const commands = ["pytest", "npm test", "npm run lint"];
  assert.deepEqual(packagePreview([manifest], [edit], "web", commands), {
    path: "web/package.json", state: "ready", changed: true,
    scripts: { pretest: "setup", test: "node --test", posttest: "teardown", lint: "lint" },
  });
  assert.equal(packagePreview([manifest], [], ".", commands)?.state, "missing");
  assert.equal(packagePreview([manifest], [], "web", ["pytest"]), null);
  for (const content of ["[]", "false", "null", '{"scripts":null}', "[", '{"scripts":[]}'])
    assert.equal(packagePreview([{ ...manifest, content }], [], "web", commands)?.state, "invalid");
  assert.deepEqual(packagePreview([{ ...manifest, content: "{}" }], [], "web", commands)?.scripts, {});
});
