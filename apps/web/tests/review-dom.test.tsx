import assert from "node:assert/strict";
import test from "node:test";
import { JSDOM } from "jsdom";
import { act, useState } from "react";
import type { WorkspaceContext } from "../app/data";
import { noteDrafts } from "../app/lib/review";

const files = ["main.py", "src/a.py", "another.py", "docs/guide.rst", "tests/test_a.py"].map(path => ({
  path, additions: 2, deletions: 1,
}));

// A jsdom mount exercises React reconciliation. Testing the patch parser alone
// cannot catch two old file panels remaining visible under a new heading.
test("file switches keep one matching diff and one note, with keyboard scope and progress", async t => {
  const dom = new JSDOM("<main></main>", { url: "http://localhost/" });
  const { window } = dom;
  Object.assign(globalThis, {
    window, document: window.document, HTMLElement: window.HTMLElement, Node: window.Node,
    sessionStorage: window.sessionStorage, localStorage: window.localStorage, IS_REACT_ACT_ENVIRONMENT: true,
  });
  Object.assign(window, { matchMedia: () => ({ matches: true, addEventListener() {}, removeEventListener() {} }) });
  const { createRoot } = await import("react-dom/client");
  const { WorkspaceProvider } = await import("../app/data");
  const { FileReview, useReviewNotes } = await import("../app/work/file-review");
  const main = document.querySelector("main")!;
  const root = createRoot(main);
  t.after(async () => {
    await act(async () => root.unmount());
    dom.window.close();
  });

  function Mount() {
    const [viewed, setViewed] = useState<string[]>([]);
    const notes = useReviewNotes(noteDrafts("test", files, path => "Note for " + path));
    return <FileReview files={files} viewed={viewed} editable pending={false} notes={notes}
      filePatch={file => "Changed content in " + file.path}
      update={(path, change) => setViewed(change.viewed ? [...viewed, path] : viewed.filter(f => f !== path))} />;
  }
  await act(async () => root.render(
    <WorkspaceProvider.Provider value={{ notify() {}, characterKeys: true } as unknown as WorkspaceContext}><Mount /></WorkspaceProvider.Provider>,
  ));
  function assertFile(index: number) {
    const selected = files[index].path;
    assert.equal(main.querySelectorAll(".diff-view").length, 1);
    assert.equal(main.querySelectorAll(".review-note").length, 1);
    assert.equal(main.querySelector(".diff-toolbar code")?.textContent, selected);
    assert.equal(main.querySelector(".diff-view")?.textContent, "Changed content in " + selected);
    assert.equal(main.querySelector("textarea")?.value, "Note for " + selected);
  }
  async function keypress(key: string, target: HTMLElement = main) {
    await act(async () => { target.dispatchEvent(new window.KeyboardEvent("keydown", { key, bubbles: true, cancelable: true })); });
  }
  assertFile(0);
  await keypress("j");
  assertFile(1);
  await keypress("v");
  assert.equal(main.querySelector<HTMLInputElement>('[type="checkbox"]')?.checked, true);
  await keypress("j", main.querySelector("textarea")!);
  await keypress("v", main.querySelector<HTMLInputElement>('[type="search"]')!);
  assertFile(1);
  assert.equal(main.querySelector("progress")?.value, 1);
  for (const index of [4, 1, 3, 2, 0]) {
    await act(async () => main.querySelectorAll("nav button")[index].dispatchEvent(new window.MouseEvent("click", { bubbles: true })));
    assertFile(index);
  }
  await keypress("k");
  assertFile(0);
  await act(async () => { main.dispatchEvent(new window.KeyboardEvent("keydown", { key: "j", bubbles: true, isComposing: true })); });
  assertFile(0);
  await act(async () => root.render(
    <WorkspaceProvider.Provider value={{ notify() {}, characterKeys: false } as unknown as WorkspaceContext}>
      <Mount />
    </WorkspaceProvider.Provider>,
  ));
  await keypress("j");
  await keypress("v");
  assertFile(0);
  assert.equal(main.querySelector("progress")?.value, 1);
  await act(async () => main.querySelector<HTMLButtonElement>('[aria-label="Next file"]')!.click());
  assertFile(1);
});

test("section review preserves full text, supports filters and never jumps while editing", async t => {
  const dom = new JSDOM("<main></main>", { url: "http://localhost/" });
  const { window } = dom;
  Object.assign(globalThis, {
    window, document: window.document, HTMLElement: window.HTMLElement, Node: window.Node,
    IS_REACT_ACT_ENVIRONMENT: true,
  });
  const { createRoot } = await import("react-dom/client");
  const { DiffSections } = await import("../app/work/diff-sections");
  const main = document.querySelector("main")!;
  const root = createRoot(main);
  t.after(async () => {
    await act(async () => root.unmount());
    dom.window.close();
  });
  const start = "--- a/file\n+++ b/file\n";
  const first = "@@ -1 +1 @@\n-blue\n+" + "blue".repeat(100) + "\n";
  const second = "@@ -72 +72 @@\n-purple\n+yellow\n";
  const patch = start + first + second;
  let closed = 0;
  const click = async (name: string) => {
    await act(async () => main.querySelector<HTMLButtonElement>(`[aria-label="${name}"]`)!.click());
  };
  const key = async (key: string, target: HTMLElement = main) => {
    await act(async () => { target.dispatchEvent(new window.KeyboardEvent("keydown", { key, bubbles: true })); });
  };
  const content = () => main.querySelector("pre")?.textContent;
  await act(async () => root.render(
    <DiffSections patch={patch} closePicker={() => closed++} toolbar={hasLines => <button disabled={!hasLines}>Note</button>}>
      {(text, wrap) => <pre data-wrap={String(wrap)}>{text}</pre>}
    </DiffSections>,
  ));
  assert.equal(content(), patch);
  assert.equal(main.querySelector("pre")!.dataset.wrap, "false");
  await click("Wrap long lines");
  assert.equal(main.querySelector("pre")!.dataset.wrap, "true");
  await key("]");
  assert.equal(content(), start + first);
  await click("Next section");
  assert.equal(content(), start + second);
  assert.equal(closed, 2);
  await click("Search sections");
  const input = main.querySelector("input")!;
  async function filter(value: string) {
    await act(async () => {
      Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, "value")!.set!.call(input, value);
      input.dispatchEvent(new window.Event("input", { bubbles: true }));
    });
  }
  await key("[", input);
  assert.equal(content(), start + second);
  await filter("blue");
  assert.equal(content(), start + first);
  assert.equal(main.querySelector("[role=status]")!.textContent, "1 of 2 sections");
  await filter("absent");
  assert.equal(content(), undefined);
  assert.match(main.textContent!, /No matching sections/);
  assert.ok(main.querySelector("button")!.disabled);
  await key("Escape", input);
  assert.equal(content(), patch);
  assert.equal(main.querySelector("input"), null);
  assert.ok(!main.querySelector("button")!.disabled);
  await key("[");
  assert.equal(content(), start + second);
  await act(async () => root.render(
    <DiffSections patch={patch} characterKeys={false} closePicker={() => closed++}>
      {text => <pre>{text}</pre>}
    </DiffSections>,
  ));
  await key("[");
  assert.equal(content(), start + second);
  await click("Previous section");
  assert.equal(content(), start + first);
});
