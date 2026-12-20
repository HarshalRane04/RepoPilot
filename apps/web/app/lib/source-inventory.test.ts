import assert from "node:assert/strict";
import test from "node:test";
import { projectFiles, proposedCheck, readSelection, supportedPath } from "./import.ts";
import { folderOptions, inventory, matching, omittedConfig, selectionSize, sizeLabel } from "./source-inventory.ts";

function source(path: string, reads: string[], text = "x") {
  const file = new File([text], path.split("/").at(-1)!);
  const read = file.arrayBuffer.bind(file);
  Object.defineProperties(file, {
    webkitRelativePath: { value: path },
    arrayBuffer: { value: () => { reads.push(path); return read(); } },
  });
  return file;
}

test("narrow 300 packages by name, folder and type before opening any file", async () => {
  const reads: string[] = [];
  const files = Array.from({ length: 300 }, (_, n) => source(`parcels/pkg/${n}/billing.ts`, reads));
  for (const path of ["services/rates/test_rates.py", "services/rates/rates.py", "services/rates/pyproject.toml",
    ".env", ".git/data.txt", "node_modules/package.json", "dist/data.md", "tokens.json", "service-account.json"]) {
    files.push(source("parcels/" + path, reads));
  }
  files.push(source("parcels/lock.json", reads, "1".repeat(100_001)));
  const data = inventory(files);
  assert.equal(data.name, "parcels");
  assert.equal(data.entries.length, 303);
  assert.deepEqual(data.large, ["lock.json"]);
  assert.equal(data.excluded, 6);
  assert.equal(data.selected.size, 0);
  assert.equal(folderOptions(data.folders, "", "").more, true);
  assert.deepEqual(folderOptions(data.folders, "", "RATES").rows, [{ path: "services/rates/", bytes: 3, count: 3 }]);
  assert.equal(folderOptions(data.folders, "services/rates/", "unknown").rows[0]?.path, "services/rates/");
  const tests = matching(data.entries, "services/", "rates", "tests", data.selected);
  const chosen = new Set(tests.map(t => t.path));
  const matches = matching(data.entries, "", "", "selection", chosen);
  assert.deepEqual(matches.map(m => m.path), ["services/rates/test_rates.py"]);
  assert.equal(selectionSize(data.entries, chosen).bytes, 1);
  assert.equal(selectionSize(data.entries).fits, false);
  assert.deepEqual(reads, []);
  const sample = await readSelection(matches.map(item => item.file), false);
  assert.deepEqual(sample.project.files, [{ path: "services/rates/test_rates.py", content: "x" }]);
  assert.deepEqual(reads, ["parcels/services/rates/test_rates.py"]);
});

test("the picker and reader enforce byte boundaries before loading contents", async () => {
  const reads: string[] = [];
  const files = Array.from({ length: 6 }, (_, n) => source(`demo/${n}.ts`, reads, "é".repeat(50_000)));
  files.push(source("demo/test.py", reads, "0".repeat(50_000)));
  assert.equal(inventory(files).selected.size, 7);
  assert.equal(sizeLabel(selectionSize(inventory(files).entries).bytes), "650 KB");
  files.push(source("demo/extra.txt", reads));
  assert.equal(inventory(files).selected.size, 0);
  await assert.rejects(readSelection(files, false), /650 KB/);
  await assert.rejects(readSelection([source("demo/huge.txt", reads, "é".repeat(50_001))], false), /100 KB/);
  assert.deepEqual(reads, []);
});

test("mixed folders, duplicate paths and sensitive contents cannot be imported", async () => {
  const reads: string[] = [];
  const file = source("app/settings.py", reads, "token = placeholder");
  const mixed = [file, source("another/place.py", reads)];
  assert.throws(() => inventory(mixed), /one root/);
  await assert.rejects(readSelection(mixed, false), /one root/);
  assert.throws(() => inventory([file, source("app/Settings.py", reads)]), /Duplicate/);
  const data = inventory([file, source("app/credentials.py", reads)]);
  assert.equal(data.excluded, 1);
  assert.deepEqual(reads, []);
  await assert.rejects(readSelection(data.entries.map(i => i.file), false), /settings.py for credentials/);
});


test("project manifests survive selection and retain the nearest working directory", async () => {
  const reads: string[] = [];
  for (const marker of projectFiles) {
    const path = "services/parcels/" + marker;
    const files = ["project/package.json", "project/" + path, "project/services/parcels/src/rates.py"].map(p => source(p, reads));
    const data = inventory(files);
    assert.equal(data.selected.has(path), true);
    assert.equal(omittedConfig(data.entries, data.selected).length, 0);
    const subset = new Set(["services/parcels/src/rates.py"]);
    assert.deepEqual(omittedConfig(data.entries, subset), [path]);
    assert.deepEqual(omittedConfig(data.entries, new Set([...subset, path])), []);
    assert.deepEqual(reads, []);
    const project = (await readSelection(files, false)).project;
    const result = proposedCheck(project.files, project.files.slice(-1));
    assert.equal(result.directory, "services/parcels");
    reads.length = 0;
  }
  for (const name of ["database.ini", "server.cfg", "test.mod", "PYTEST.INI", "tox.ini.old"]) assert.equal(supportedPath(name), false);
  for (const name of ["run.cjs", "a.mts", "retry.test.cjs", "cli.cts"]) assert.equal(supportedPath(name), true);
});

test("the picker offers only missing configs of selected projects, preserving path boundaries", () => {
  const reads: string[] = [];
  const data = inventory(["pytest.toml", "app/package.json", "app/b.cjs", "app-test/setup.cfg", "app-test/pytest.ini", "app-test/a.py", "root.py"]
    .map(path => source("p/" + path, reads)));
  const selected = new Set(["app-test/a.py", "app-test/setup.cfg", "root.py"]);
  assert.deepEqual(omittedConfig(data.entries, selected), ["app-test/pytest.ini", "pytest.toml"]);
  assert.deepEqual(reads, []);
});
