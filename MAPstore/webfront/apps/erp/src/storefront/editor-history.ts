import type { StorefrontModule } from "./editor-state";

export interface HistoryContent { template: string; modules: StorefrontModule[] }

// History never captures server revision or transport metadata.
export class EditorHistory {
  private past: HistoryContent[] = [];
  private future: HistoryContent[] = [];
  epoch = 0;
  get canUndo() { return this.past.length > 0; }
  get canRedo() { return this.future.length > 0; }
  reset() { this.past = []; this.future = []; this.epoch += 1; }
  record(before: HistoryContent, after: HistoryContent) {
    if (JSON.stringify(before) === JSON.stringify(after)) return false;
    this.past.push(this.snapshot(before));
    if (this.past.length > 100) this.past.shift();
    this.future = [];
    return true;
  }
  undo(current: HistoryContent) {
    const previous = this.past.pop();
    if (!previous) return null;
    this.future.push(this.snapshot(current));
    return previous;
  }
  redo(current: HistoryContent) {
    const next = this.future.pop();
    if (!next) return null;
    this.past.push(this.snapshot(current));
    return next;
  }
  private snapshot(content: HistoryContent): HistoryContent {
    return structuredClone({ template: content.template, modules: content.modules });
  }
}

export function historyShortcut(event: { key: string; ctrlKey: boolean; metaKey: boolean; altKey: boolean; shiftKey: boolean; isComposing: boolean; defaultPrevented: boolean }, editable: boolean) {
  if (editable || event.isComposing || event.defaultPrevented || event.altKey || !(event.ctrlKey || event.metaKey)) return null;
  const key = event.key.toLowerCase();
  if (key === "z") return event.shiftKey ? "redo" : "undo";
  if (key === "y" && !event.shiftKey) return "redo";
  return null;
}
