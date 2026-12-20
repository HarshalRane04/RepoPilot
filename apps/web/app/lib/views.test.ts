import assert from "node:assert/strict";
import test from "node:test";
import { namedView, putView, readViews, sameFilters, viewLink, viewsKey, type ViewSettings } from "./views.ts";

const settings: ViewSettings = {
  agents: true, query: "  FIX-147  ", view: "blocked", repository: crypto.randomUUID(),
  compare: false, offset: 40, selected: crypto.randomUUID(),
};

test("only an opaque local ID goes into a saved view link", () => {
  const item = namedView("  Pinned task  ", settings);
  assert.equal(item.name, "Pinned task");
  assert.equal(item.query, "FIX-147");
  assert.equal(item.offset, 40);
  assert.equal(item.selected, settings.selected);
  assert.equal(viewLink(item), "#agent-runs?saved=" + item.id);
  const restored = readViews(JSON.stringify([item]));
  assert.deepEqual(restored, [item]);
  assert.equal(sameFilters(item, { ...settings, selected: "new" }), true);
  assert.equal(sameFilters(item, { ...settings, repository: null }), false);
  for (const [agents, compare] of [[false, false], [false, true], [true, true]]) {
    const list = namedView("Daily tasks", { ...settings, agents, compare });
    assert.equal(list.compare, agents && compare);
    assert.equal(list.selected, undefined);
    assert.equal(list.offset, 0);
  }
});

test("view changes preserve their ID, avoid overwriting names and reject corrupt storage", () => {
  const item = namedView("Review", settings);
  const changed = namedView("Review next", { ...settings, view: "review" }, item.id);
  assert.deepEqual(putView([item], changed), [changed]);
  assert.throws(() => putView([item], namedView("REVIEW", settings)), /taken/);
  assert.throws(() => namedView(" ", settings), /name/);
  for (const invalid of [null, "", "[", JSON.stringify({}), JSON.stringify([null])]) assert.deepEqual(readViews(invalid), []);
  const mixed = [item, item, ...[{ repository: undefined }, { repository: [] }, { view: "none" },
    { query: "x".repeat(121) }, { offset: -40 }, { compare: 1 }, { selected: "elsewhere" }].map(fields => ({
      ...item, id: crypto.randomUUID(), ...fields,
    }))];
  assert.deepEqual(readViews(JSON.stringify(mixed)), [item]);
});

test("saved views are separated by account and API origin", () => {
  const key = viewsKey("dev", "http://localhost:8000");
  assert.notEqual(key, viewsKey("another", "http://localhost:8000"));
  assert.notEqual(key, viewsKey("dev", "http://localhost:8001"));
  assert.equal(key, viewsKey("dev", "http://user:secret@localhost:8000/?token=hidden"));
});
