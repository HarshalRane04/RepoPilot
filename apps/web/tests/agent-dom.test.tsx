import assert from "node:assert/strict";
import test, { type TestContext } from "node:test";
import { JSDOM } from "jsdom";
import { act } from "react";
import type { Review, Task } from "../lib/api";
import type { WorkspaceContext } from "../app/data";
import { currentRoute } from "../app/lib/workspace";

async function setup(context: TestContext) {
  const dom = new JSDOM("<main id='main'></main>", { url: "http://localhost/#agent-runs" });
  const { window } = dom;
  const scrolled: Array<string | undefined> = [];
  window.HTMLElement.prototype.scrollIntoView = function () { scrolled.push(this.dataset.id); };
  Object.assign(globalThis, {
    window, document: window.document, HTMLElement: window.HTMLElement, Node: window.Node,
    IS_REACT_ACT_ENVIRONMENT: true,
  });
  Object.assign(window, { matchMedia: () => ({ matches: false, addEventListener() {}, removeEventListener() {} }) });
  const { createRoot } = await import("react-dom/client");
  const main = document.querySelector("main")!;
  const root = createRoot(main);
  const oldFetch = globalThis.fetch;
  context.after(async () => {
    await act(async () => root.unmount());
    globalThis.fetch = oldFetch;
    dom.window.close();
  });
  async function keypress(key: string, target: HTMLElement = main) {
    await act(async () => { target.dispatchEvent(new window.KeyboardEvent("keydown", { key, bubbles: true, cancelable: true })); });
  }
  return { root, main, window, keypress, scrolled };
}

test("workspace routes recover after a missed fragment event or a history traversal", async t => {
  const { root, main, window } = await setup(t);
  const { useWorkspaceRoute } = await import("../app/use-workspace-route");
  function Route() {
    const { view, entityId, taskTab } = useWorkspaceRoute();
    return <span>{[view, entityId, taskTab].filter(Boolean).join(" ")}</span>;
  }
  await act(async () => { root.render(<Route />); });
  assert.equal(main.textContent, "agent-runs");
  for (const event of ["hashchange", "popstate", "pageshow", "focus", "visibilitychange"]) {
    const target = event === "visibilitychange" ? window.document : window;
    window.history.replaceState({}, "", "#issues/" + event + "?tab=activity");
    await act(async () => { target.dispatchEvent(new window.Event(event)); });
    assert.equal(main.textContent, "issue-detail " + event + " activity");
  }
});

test("focus follows keyboard selection, preserves history and opens the corresponding evidence", async t => {
  const { root, main, window, keypress, scrolled } = await setup(t);
  const { WorkspaceProvider } = await import("../app/data");
  const { Agents } = await import("../app/tasks");
  const { SWRConfig } = await import("swr");
  const items = ["Queue work", "Check discount", "Inspect diff"].map((title, i) => ({
    id: "item-" + i, title, repository_id: "r", plan_id: "plan-" + i,
    edit_origin: i === 1 ? "mcp" : "exact", source_ref: String(i).repeat(40), number: -i - 1, run_id: "run-" + i,
    updated_at: "2026-12-12T00:00:00Z", status: ["queued", "blocked", "local_review"][i],
    state: ["QUEUED", "FAILED", "LOCAL_REVIEW"][i], failure_stage: i === 1 ? "checks" : undefined,
  })) as Task[];
  const queue = { items, offset: 0, limit: 40, total: 3, counts: { all: 3, active: 1, blocked: 1, review: 1, done: 0 } };
  const value = {
    data: { runtime: { environment: "local" }, user: { username: "dev", role: "admin" }, repositories: [{ id: "r", owner: "local", name: "test" }], queue },
    route: currentRoute("#agent-runs"), characterKeys: true,
  } as unknown as WorkspaceContext;
  window.history.replaceState({ existing: "preserve me" }, "");
  const requests: string[] = [];
  globalThis.fetch = async input => {
    const path = new URL(String(input)).pathname;
    requests.push(path);
    if (path === "/workspace/queue") return Response.json(queue);
    const item = items.find(task => path === "/workspace/runs/" + task.run_id);
    if (!item) return Response.json({}, { status: 404 });
    return Response.json({ id: item.run_id, plan_id: item.id === "item-2" ? "wrong" : item.plan_id,
      scope: { kind: item.id === "item-0" ? "proposed" : "recorded", count: 1, paths: [item.id + ".py"],
        command_source: item.id === "item-0" ? "plan" : "result",
        commands: [item.id === "item-0" ? "pytest" : "python -m pytest"], command_count: 1, directory: "api", additions: 3, deletions: 1 },
      state: item.state, events: [], models: [] });
  };
  const config = { provider: () => new Map(), dedupingInterval: 0 };
  const mount = async (key: string, characterKeys = true) => act(async () => {
    root.render(<SWRConfig value={config}><WorkspaceProvider.Provider value={{ ...value, characterKeys }}>
      <Agents key={key} />
    </WorkspaceProvider.Provider></SWRConfig>);
  });
  function assertSelected(index: number, tab: string) {
    const task = items[index];
    assert.equal(main.querySelector(".run-item[aria-pressed=true]")?.getAttribute("data-id"), task.id);
    const heading = main.querySelector("#focused-run h2 a");
    assert.equal(heading?.textContent, task.title);
    assert.equal(heading?.getAttribute("href"), "#issues/" + task.id + "?tab=" + tab);
    assert.equal(scrolled.at(-1), task.id);
  }
  await mount("disabled", false);
  await keypress("j");
  assertSelected(0, "activity");
  await mount("initial");
  assertSelected(0, "activity");
  const planned = main.querySelector<HTMLAnchorElement>(".run-summary a:last-child");
  assert.match(planned?.textContent ?? "", /Planned.*pytest/);
  assert.equal(planned?.getAttribute("href"), "#issues/item-0?tab=plan");
  await keypress("j");
  assertSelected(1, "checks");
  assert.match(main.querySelector("#focused-run")!.textContent!, /MCP proposal/);
  const links = main.querySelectorAll<HTMLAnchorElement>(".run-summary a");
  assert.equal(links[0].getAttribute("href"), "#issues/item-1?tab=changes");
  assert.match(links[0].textContent!, /Recorded.*item-1\.py.*\+3.*−1/);
  assert.match(links[1].textContent!, /Result.*python -m pytest.*api\//);
  assert.equal(links[1].getAttribute("href"), "#issues/item-1?tab=checks");
  await keypress("j", main.querySelector<HTMLInputElement>("[type=search]")!);
  assertSelected(1, "checks");
  await keypress("j");
  assertSelected(2, "changes");
  assert.equal(main.querySelector(".run-summary"), null);
  await keypress("k");
  assertSelected(1, "checks");
  assert.equal(window.history.state.existing, "preserve me");
  assert.equal(window.history.state.repoPilotQueue.state.selected, "item-1");
  await mount("returned");
  assertSelected(1, "checks");
  assert.ok(requests.includes("/workspace/runs/run-1"));
  const layouts = main.querySelectorAll<HTMLButtonElement>("[aria-label='Agent layout'] button");
  await act(async () => layouts[1].click());
  assert.equal(main.querySelector(".run-inspector"), null);
  assert.equal(main.querySelectorAll(".agent-row").length, 3);
  await act(async () => layouts[0].click());
  assertSelected(1, "checks");
});

test("an original log is visible only for the right job, snapshot, command, validation and patch", async t => {
  const { root, main } = await setup(t);
  const { Comparison } = await import("../app/work/comparison");
  const check: Review["checks"][number] = {
    id: "v", command: "python -m pytest", status: "failed", duration_ms: 13, current: true, backend: "remote",
    artifact_id: "patched", summary: null,
  };
  const comparison = {
    job_id: "j", status: "passed" as const, duration_ms: 27, artifact_id: "original", snapshot_hash: "s",
    completed_at: "2026-12-12T00:00:00Z", reason: null,
  };
  const record = {
    ...comparison, compared_patch_hash: "p", command: check.command, validation_id: "v", stdout: "2 passed in 0.10s",
  };
  let log = { ...record };
  globalThis.fetch = async () => Response.json(log);
  const render = async (id: string) => act(async () => {
    root.render(<Comparison check={{ ...check, comparison: { ...comparison, artifact_id: id } }}
      output="1 failed in 0.10s" runId="r" digest="p" enabled />);
  });
  await render("original");
  assert.match(main.textContent!, /2 passed/);
  assert.match(main.textContent!, /1 failed/);
  assert.match(main.textContent!, /Only the patch failed/);
  for (const field of ["job_id", "compared_patch_hash", "status", "snapshot_hash", "command", "validation_id"]) {
    log = { ...record, [field]: "mismatched" };
    await render(field);
    assert.match(main.textContent!, /could not be matched/);
    assert.doesNotMatch(main.textContent!, /Inspect original output|2 passed/);
  }
});

test("saved agent views restore a local filter before querying and cannot silently widen on missing data", async t => {
  const { root, main, window } = await setup(t);
  const { WorkspaceProvider } = await import("../app/data");
  const { Agents } = await import("../app/tasks");
  const { namedView, viewLink, viewsKey } = await import("../app/lib/views");
  const { SWRConfig } = await import("swr");
  const { useState } = await import("react");
  const item = namedView("Regression triage", {
    repository: crypto.randomUUID(), query: "FIX-147", agents: true,
    view: "blocked", compare: true, offset: 0,
  });
  const oldStorage = Object.getOwnPropertyDescriptor(globalThis, "localStorage");
  Object.defineProperty(globalThis, "localStorage", { configurable: true, value: window.localStorage });
  t.after(() => {
    if (oldStorage) Object.defineProperty(globalThis, "localStorage", oldStorage);
    else Reflect.deleteProperty(globalThis, "localStorage");
  });
  const key = viewsKey("dev", "http://localhost:8000");
  localStorage.setItem(key, JSON.stringify([item]));
  window.history.replaceState({}, "", viewLink(item));
  const requests: URL[] = [];
  const queue = { items: [], offset: 0, limit: 40, total: 0, counts: { all: 0, active: 0 } };
  globalThis.fetch = async input => {
    requests.push(new URL(String(input)));
    return Response.json(queue);
  };
  const config = { provider: () => new Map(), dedupingInterval: 0 };
  function Host({ available }: { available: boolean }) {
    const [id, setScope] = useState<string | null>(null);
    const repositories = available ? [{ id: item.repository, name: "window", owner: "dev" }] : [];
    const value = {
      data: { runtime: { environment: "local" }, user: { username: "dev", role: "admin" }, repositories, queue },
      route: currentRoute(viewLink(item)), scope: repositories.find(r => r.id === id), setScope,
    } as unknown as WorkspaceContext;
    return <SWRConfig value={config}><WorkspaceProvider.Provider value={value}>
      <Agents />
    </WorkspaceProvider.Provider></SWRConfig>;
  }
  await act(async () => root.render(<Host available={false} />));
  assert.match(main.textContent || "", /Repository unavailable/);
  assert.equal(requests.length, 0);
  await act(async () => root.render(<Host available />));
  assert.ok(requests.length > 0);
  for (const { searchParams } of requests) {
    assert.equal(searchParams.get("repository_id"), item.repository);
    assert.equal(searchParams.get("view"), "blocked");
    assert.equal(searchParams.get("q"), "FIX-147");
  }
  assert.equal(main.querySelector("[aria-label='Agent layout'] [aria-pressed=true]")?.textContent, "Compare");
  assert.equal(main.querySelector<HTMLInputElement>("input[type=search]")?.value, "FIX-147");
  assert.ok(!window.location.hash.includes("FIX-147"));
  await act(async () => {
    localStorage.removeItem(key);
    window.dispatchEvent(new window.Event("storage"));
  });
  assert.match(main.textContent || "", /Saved view unavailable/);
});

test("the check picker preserves execution order, excludes aliases and enforces the approved limit", async t => {
  const { root, main, window } = await setup(t);
  const { ReviewChecks } = await import("../app/components/review-checks");
  let values: string[] = [];
  const render = async (disabled = false) => act(async () => {
    root.render(<ReviewChecks values={values} disabled={disabled} change={next => { values = next; }} />);
  });
  const get = (name: string) => main.querySelector<HTMLSelectElement>('select[aria-label="' + name + '"]')!;
  const choose = async (name: string, value: string) => {
    const select = get(name);
    assert.ok([...select.options].some(o => o.value === value && !o.disabled));
    await act(async () => {
      select.value = value;
      select.dispatchEvent(new window.Event("change", { bubbles: true }));
    });
    await render();
  };
  await render();
  assert.equal(get("Add check"), null);
  await choose("Check command", "pytest");
  assert.ok(![...get("Add check").options].some(o => o.value.includes("pytest")));
  await choose("Add check", "npm test");
  assert.equal([...get("Check command 2").options].find(o => o.value === "pytest")?.disabled, true);
  await choose("Add check", "ruff check .");
  assert.deepEqual(values, ["pytest", "npm test", "ruff check ."]);
  assert.equal(get("Add check"), null);
  await act(async () => main.querySelector<HTMLButtonElement>('button[aria-label="Remove pytest"]')!.click());
  await render();
  assert.deepEqual(values, ["npm test", "ruff check ."]);
  await choose("Check command 2", "python -m pytest");
  assert.deepEqual(values, ["npm test", "python -m pytest"]);
  await render(true);
  assert.ok(get("Check command").matches(":disabled"));
  assert.ok(get("Add check").matches(":disabled"));
});

test("a task repository filter cannot hide saved GitHub snapshots or change when clearing PR filters", async t => {
  const { root, main, window } = await setup(t);
  const { SavedList } = await import("../app/saved-pulls");
  const { WorkspaceProvider } = await import("../app/data");
  const repos = ["9a1a1e5", "81f53c9"].map(id => ({ id, name: "parcels", owner: "local", last_indexed_sha: id }));
  let scoped = false;
  const value = {
    scope: repos[1], setScope() { scoped = true; }, data: { repositories: repos },
    route: currentRoute("#pull-requests?list=saved"),
  } as unknown as WorkspaceContext;
  const items = ["pallets/flask", "example/other"].map((repository, index) => ({
    id: String(index), repository, title: "Review " + index, file_count: 4, viewed_count: 1, failed: 0, warnings: [],
    author: "dev", state: "merged", head: "1".repeat(40), additions: 5, deletions: 2, number: 45,
    fetched_at: "2026-12-19T10:00:00Z",
  }));
  const list = { data: { items, limit: 60 } } as unknown as Parameters<typeof SavedList>[0]["list"];
  await act(async () => root.render(<WorkspaceProvider.Provider value={value}><SavedList list={list} /></WorkspaceProvider.Provider>));
  assert.equal(main.querySelectorAll("article").length, 2);
  const repo = main.querySelector<HTMLSelectElement>('[aria-label="Saved GitHub repository"]')!;
  assert.deepEqual(Array.from(repo.options, o => o.value), ["", "example/other", "pallets/flask"]);
  await act(async () => {
    repo.value = "pallets/flask";
    repo.dispatchEvent(new window.Event("change", { bubbles: true }));
  });
  assert.equal(main.querySelectorAll("article").length, 1);
  assert.match(main.querySelector("article")!.textContent!, /pallets\/flask/);
  const click = async (label: string) =>
    act(async () => [...main.querySelectorAll("button")].find(btn => btn.textContent === label)!.click());
  await click("Open");
  assert.equal(main.querySelectorAll("article").length, 0);
  await click("Clear filters");
  assert.equal(main.querySelectorAll("article").length, 2);
  assert.equal(scoped, false);
});

test("the coding handoff distinguishes identical titles and reaches tasks beyond page one", async t => {
  const { root, main, window } = await setup(t);
  Object.assign(window.HTMLDialogElement.prototype, {
    showModal(this: HTMLElement) { this.setAttribute("open", ""); }, close(this: HTMLElement) { this.removeAttribute("open"); },
  });
  const { default: AgentHandoff } = await import("../app/agent-handoff");
  const { WorkspaceProvider } = await import("../app/data");
  const { SWRConfig } = await import("swr");
  const items = ["9a1a1e5", "81f53c9", "bbbbbbb"].map((source_ref, index) => ({
    id: "project-" + index, title: "Shipping", number: -1, source_ref, status: "approval", repository_id: "repo-" + index,
  }));
  const first = { items: items.slice(0, 2), counts: { active: 0 }, total: 41, offset: 0, limit: 40 };
  const value = { data: { queue: first,
    repositories: items.map(item => ({ id: item.repository_id, name: "parcels", owner: "local" })),
  } } as unknown as WorkspaceContext;
  const requests: string[] = [];
  globalThis.fetch = async input => {
    const path = new URL(String(input));
    requests.push(path.pathname + path.search);
    return Response.json({ ...first, items: [items[2]], offset: 40 });
  };
  await act(async () => root.render(<SWRConfig value={{ provider: () => new Map() }}>
    <WorkspaceProvider.Provider value={value}><AgentHandoff close={() => {}} /></WorkspaceProvider.Provider>
  </SWRConfig>));
  const refs = () => [...main.querySelectorAll(".choose-agent-task code")].map(code => code.textContent);
  assert.deepEqual(refs(), ["T-1 · 9a1a1e5", "T-1 · 81f53c9"]);
  await act(async () => main.querySelector<HTMLButtonElement>('[aria-label="Next page"]')!.click());
  assert.deepEqual(refs(), ["T-1 · bbbbbbb"]);
  assert.ok(requests.some(url => url.includes("offset=40")));
  await act(async () => main.querySelector<HTMLButtonElement>('[aria-label="Previous page"]')!.click());
  assert.deepEqual(refs(), ["T-1 · 9a1a1e5", "T-1 · 81f53c9"]);
});


test("session progress is owner-only, keeps concurrent clients independent and links only the recorded return", async t => {
  const { root, main, window } = await setup(t);
  const { WorkspaceProvider } = await import("../app/data");
  const { CodingSessions } = await import("../app/components/coding-sessions");
  const { SWRConfig } = await import("swr");
  const time = "2026-12-13T11:00:00Z";
  const row = {
    session: "one", task: "t", client: "claude", status: "no_proposal", proposing: true,
    plan: "old", version: 2, calls: { task_status: 1 }, started_at: time, updated_at: time,
  };
  const requests: string[] = [];
  globalThis.fetch = async input => {
    const url = new URL(String(input));
    requests.push(url.pathname + url.search);
    return Response.json({ sessions: [row, { ...row, client: "codex", session: "two", status: "proposed",
      proposal: "new", proposal_version: 3, calls: { read_lines: 3, propose_lines: 1 } }] });
  };
  let opens = 0;
  const config = { provider: () => new Map(), dedupingInterval: 0 };
  const mount = async (mode: string, plan: string) => {
    const value = { data: { user: { role: "owner", mode }, runtime: { environment: "local" } } } as unknown as WorkspaceContext;
    await act(async () => root.render(<SWRConfig value={config}><WorkspaceProvider.Provider value={value}>
      <CodingSessions view="history" task="t" plan={plan} onReview={() => { opens++; }} />
    </WorkspaceProvider.Provider></SWRConfig>));
  };
  await mount("github-oauth", "old");
  assert.equal(requests.length, 0);
  await mount("local-dev-header-auth", "old");
  assert.equal(requests[0], "/integrations/sessions?task=t");
  assert.match(main.textContent || "", /Claude Code.*No proposal returned.*Codex.*Submitted v3.*Read file lines ×3/);
  assert.equal(main.querySelectorAll("button").length, 1);
  await act(async () => { main.querySelector("button")!.dispatchEvent(new window.MouseEvent("click", { bubbles: true })); });
  assert.equal(opens, 1);
  await mount("local-dev-header-auth", "new");
  assert.equal(main.querySelectorAll("button").length, 0);
});


test("PR checks compare on demand, preserve the exact check and protect an existing task draft", async t => {
  const { root, main, window } = await setup(t);
  const { PullChecks } = await import("../app/work/pull-checks");
  const { WorkspaceProvider } = await import("../app/data");
  const { draftKey, loadDraft, saveDraft, emptyDraft } = await import("../app/lib/drafts");
  const { SWRConfig } = await import("swr");
  const previous = Object.getOwnPropertyDescriptor(globalThis, "sessionStorage");
  Object.defineProperty(globalThis, "sessionStorage", { configurable: true, value: window.sessionStorage });
  t.after(() => {
    if (previous) Object.defineProperty(globalThis, "sessionStorage", previous);
    else Reflect.deleteProperty(globalThis, "sessionStorage");
  });
  window.HTMLDialogElement.prototype.showModal = function () { this.open = true; };
  window.HTMLDialogElement.prototype.close = function () { this.open = false; };
  const head = "a".repeat(40);
  const base = "b".repeat(40);
  const check = { source: "checks", name: "test", run_id: "17", status: "failure" };
  const pull = {
    repository: "org/core", number: 7, url: "https://github.com/org/core/pull/7", id: "save", version: 4,
    head, base, warnings: [], checks: [check], failed: 1, check_count: 1, succeeded: 0,
  } as unknown as Parameters<typeof PullChecks>[0]["pull"];
  const repo = {
    name: "core", owner: "local", id: "copy", snapshot: true, index_id: "source", index_status: "ready",
    test_file_count: 0, indexed_file_count: 4, base_sha: head, last_indexed_sha: head,
  };
  const value = { data: {
    runtime: { environment: "local" }, user: { mode: "local-dev-header-auth", role: "owner", username: "dev" },
    queue: { total: 2, items: [
      { id: "original", reference_url: pull.url + "/checks?check_run_id=17", source_ref: head, status: "investigated", number: -4 },
      { id: "wrong", reference_url: pull.url + "/checks?check_run_id=17", source_ref: base, status: "investigated", number: -5 },
    ] },
    repositories: [repo, { ...repo, id: "dirty", worktree_count: 1 }, { ...repo, id: "older", base_sha: base }],
  } } as unknown as WorkspaceContext;
  const calls: string[] = [];
  const link = pull.url + "/checks?check_run_id=17";
  globalThis.fetch = async (input, options) => {
    const request = new URL(String(input));
    calls.push(request.pathname);
    if (request.pathname === "/workspace/queue") {
      assert.equal(request.searchParams.get("q"), link);
      return Response.json({ items: [
        { title: "Earlier investigation", id: "old", reference_url: link, number: -3, status: "needs_edits" },
        { title: "Unrelated", reference_url: link + "9" },
      ] });
    }
    assert.equal(request.pathname, "/saved-pulls/save/compare-checks");
    assert.deepEqual(JSON.parse(String(options?.body)), { version: 4 });
    return Response.json({ id: "save", head, base, version: 4, checks: [{ ...check, match: "matched", base: { status: "success" },
      job: { workflow: "CI", run: "10", steps: ["Validate input"] } }] });
  };
  const key = draftKey("dev", repo.id);
  assert.ok(saveDraft(key, { ...emptyDraft(), title: "Keep my edits" }));
  const click = async (label: string) => {
    const target = Array.from(main.querySelectorAll("button")).find(b => b.textContent === label);
    assert.ok(target, label);
    await act(async () => target.click());
  };
  await act(async () => root.render(<SWRConfig value={{ provider: () => new Map() }}>
    <WorkspaceProvider.Provider value={value}><PullChecks pull={pull} disabled={false} /></WorkspaceProvider.Provider>
  </SWRConfig>));
  assert.deepEqual(calls, []);
  assert.equal(main.querySelector(".ci-task-link")?.getAttribute("href"), "#issues/original?tab=plan");
  assert.match(main.querySelector(".ci-task-link")!.textContent!, /Read finding/);
  assert.equal(main.querySelectorAll(".ci-task-link").length, 1);
  await click("Compare with base");
  assert.match(main.textContent!, /1 of 1 matched/);
  assert.ok(main.querySelector('a[href="https://github.com/org/core/actions/runs/10/job/17"]'));
  await click("Draft task");
  assert.match(main.textContent!, /Earlier investigation/);
  assert.doesNotMatch(main.textContent!, /Unrelated/);
  const picker = main.querySelector<HTMLSelectElement>('select[aria-label="PR head snapshot"]')!;
  assert.deepEqual(Array.from(picker.options).map(o => o.value), ["", "copy"]);
  await act(async () => {
    picker.value = "copy";
    picker.dispatchEvent(new window.Event("change", { bubbles: true }));
  });
  assert.match(main.textContent!, /already has a draft/);
  const existing = Array.from(main.querySelectorAll("a")).find(a => a.textContent === "Open draft");
  assert.equal(existing?.getAttribute("href"), "#new-task?repo=copy");
  assert.match(main.textContent!, /no detected tests/);
  const command = main.querySelector<HTMLSelectElement>("dialog label select")!;
  assert.equal(command.selectedOptions[0].textContent, "Investigate first");
  assert.equal(command.value, "");
  assert.equal([...main.querySelectorAll("button")].find(b => b.textContent?.trim() === "Open new draft")?.disabled, true);
  assert.equal(loadDraft(key).title, "Keep my edits");
  assert.deepEqual(calls, ["/saved-pulls/save/compare-checks", "/workspace/queue"]);
});
