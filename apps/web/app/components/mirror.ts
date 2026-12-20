import { Compartment, EditorState, Transaction } from "@codemirror/state";
import { EditorView, highlightActiveLine, highlightActiveLineGutter, keymap, lineNumbers } from "@codemirror/view";
import { defaultKeymap, history, historyKeymap } from "@codemirror/commands";
import { bracketMatching, HighlightStyle, indentOnInput, indentUnit, syntaxHighlighting } from "@codemirror/language";
import { gotoLine, openSearchPanel, searchKeymap } from "@codemirror/search";
import { python } from "@codemirror/lang-python";
import { javascript } from "@codemirror/lang-javascript";
import { json } from "@codemirror/lang-json";
import { tags } from "@lezer/highlight";

const colors = HighlightStyle.define([
  { tag: [tags.keyword, tags.modifier], color: "var(--accent)" },
  { tag: [tags.function(tags.variableName), tags.function(tags.propertyName)], color: "var(--warning)" },
  { tag: [tags.number, tags.bool, tags.null, tags.typeName, tags.className], color: "var(--info)" },
  { tag: [tags.string, tags.regexp, tags.special(tags.string)], color: "var(--positive)" },
  { tag: tags.comment, color: "var(--quiet)", fontStyle: "italic" },
  { tag: tags.invalid, color: "var(--danger)" },
]);

function language(path: string) {
  if (/\.py$/i.test(path)) return [python(), indentUnit.of("    ")];
  if (/\.(?:[jt]sx?|[cm][jt]s)$/i.test(path)) return javascript({ jsx: /x$/i.test(path), typescript: /\.(?:tsx?|[cm]ts)$/i.test(path) });
  if (/\.json$/i.test(path)) return json();
  return [];
}

const protection = new Compartment();
function access(locked: boolean) {
  return [EditorState.readOnly.of(locked), EditorView.editable.of(!locked),
    EditorView.contentAttributes.of({ "aria-readonly": String(locked), tabindex: "0" })];
}

export function mountSource(host: HTMLElement, path: string, text: string, locked: boolean,
  change: (value: string) => void, cursor: (line: number, column: number) => void) {
  const view = new EditorView({
    doc: text, parent: host,
    extensions: [
      EditorView.contentAttributes.of({
        "aria-label": "Source for " + path, "aria-multiline": "true", spellcheck: "false", autocorrect: "off",
      }),
      protection.of(access(locked)), language(path), syntaxHighlighting(colors),
      lineNumbers(), highlightActiveLine(), highlightActiveLineGutter(),
      history({ minDepth: 30 }), bracketMatching(), indentOnInput(), EditorView.lineWrapping,
      // Preserve native Tab traversal. Mod-[ and Mod-] indent or unindent a selection.
      keymap.of([...defaultKeymap, ...historyKeymap, ...searchKeymap]),
      EditorView.updateListener.of(update => {
        if (update.docChanged && update.transactions.some(t => t.annotation(Transaction.addToHistory) !== false))
          change(update.state.doc.toString());
        if (update.docChanged || update.selectionSet) {
          const head = update.state.selection.main.head;
          const line = update.state.doc.lineAt(head);
          cursor(line.number, head - line.from + 1);
        }
      }),
    ],
  });
  return {
    sync(value: string, readOnly: boolean) {
      if (view.state.readOnly !== readOnly) view.dispatch({ effects: protection.reconfigure(access(readOnly)) });
      if (view.state.doc.toString() !== value.replace(/\r\n?/g, "\n")) {
        view.dispatch({ changes: { from: 0, to: view.state.doc.length, insert: value },
          annotations: Transaction.addToHistory.of(false) });
      }
    },
    go(number?: number) {
      if (number && number > 0 && number <= view.state.doc.lines) {
        const line = view.state.doc.line(number);
        view.dispatch({ selection: { anchor: line.from }, effects: EditorView.scrollIntoView(line.from, { y: "center" }) });
      }
      view.focus();
      host.scrollIntoView({ block: "nearest" });
    },
    find: () => openSearchPanel(view),
    line: () => gotoLine(view),
    destroy: () => view.destroy(),
  };
}
