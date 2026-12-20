// A screen reader, IME or dictation session can send unmodified character
// keys. Keep search with Ctrl/Cmd+K independent of the global opt-out.
export const characterKeyPreference = "repopilot.characterKeys";

export function allowCharacterKey(e: KeyboardEvent) {
  if (e.defaultPrevented || e.isComposing || e.ctrlKey || e.altKey || e.metaKey) return false;
  if (e.target instanceof HTMLElement && (e.target.isContentEditable ||
      e.target.closest("input,textarea,select,[contenteditable]:not([contenteditable=false]),[role=textbox],[role=combobox]"))) return false;
  return !document.querySelector("dialog[open]");
}
