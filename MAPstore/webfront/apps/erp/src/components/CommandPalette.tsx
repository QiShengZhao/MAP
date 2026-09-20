import { useEffect, useMemo, useRef, useState } from "react";
import { useNavigate } from "react-router-dom";
import { Button } from "@shop/shared";
import { searchErpNavigation, type ErpNavItem } from "../navigation";

interface CommandPaletteProps {
  open: boolean;
  onClose: () => void;
  items: ErpNavItem[];
}

/** Keyboard-first route/action search. Items are already permission-filtered by Layout. */
export function CommandPalette({ open, onClose, items }: CommandPaletteProps) {
  const navigate = useNavigate();
  const [query, setQuery] = useState("");
  const [activeIndex, setActiveIndex] = useState(0);
  const previousFocus = useRef<HTMLElement | null>(null);
  const dialogRef = useRef<HTMLDivElement>(null);
  const inputRef = useRef<HTMLInputElement>(null);
  const matches = useMemo(() => searchErpNavigation(query, items), [items, query]);

  useEffect(() => {
    if (!open) return;
    previousFocus.current = document.activeElement as HTMLElement | null;
    setQuery("");
    setActiveIndex(0);
    const frame = requestAnimationFrame(() => inputRef.current?.focus());
    return () => { cancelAnimationFrame(frame); previousFocus.current?.focus(); };
  }, [open]);

  useEffect(() => {
    if (!open) return;
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Tab") {
        const controls = dialogRef.current?.querySelectorAll<HTMLElement>('input, button:not([disabled])');
        if (controls?.length) {
          const first = controls[0], last = controls[controls.length - 1];
          if (event.shiftKey && document.activeElement === first) { event.preventDefault(); last.focus(); }
          else if (!event.shiftKey && document.activeElement === last) { event.preventDefault(); first.focus(); }
        }
      }
      if (event.key === "Escape") { event.preventDefault(); onClose(); }
      if (event.key === "ArrowDown") {
        event.preventDefault();
        setActiveIndex((index) => Math.min(index + 1, Math.max(matches.length - 1, 0)));
      }
      if (event.key === "ArrowUp") {
        event.preventDefault();
        setActiveIndex((index) => Math.max(index - 1, 0));
      }
      if (event.key === "Enter" && event.target === inputRef.current && matches[activeIndex]) {
        event.preventDefault();
        navigate(matches[activeIndex].route);
        onClose();
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [activeIndex, matches, navigate, onClose, open]);

  useEffect(() => { dialogRef.current?.querySelector('[aria-selected="true"]')?.scrollIntoView({ block: "nearest" }); }, [activeIndex]);
  if (!open) return null;
  return (
    <div className="fixed inset-0 z-40 bg-black/30 px-4 pt-[12vh] backdrop-blur-sm" onMouseDown={onClose}>
      <div
        ref={dialogRef}
        role="dialog"
        aria-modal="true"
        aria-label="全局搜索与命令面板"
        className="mx-auto w-full max-w-2xl overflow-hidden rounded-2xl border border-border bg-white shadow-2xl"
        onMouseDown={(event) => event.stopPropagation()}
      >
        <div className="flex items-center gap-3 border-b border-border px-4">
          <span className="text-lg text-dim" aria-hidden>⌕</span>
          <input
            ref={inputRef}
            role="combobox" aria-expanded="true" aria-controls="erp-search-results" aria-autocomplete="list" aria-activedescendant={matches[activeIndex] ? `erp-search-option-${activeIndex}` : undefined}
            value={query}
            onChange={(event) => { setQuery(event.target.value); setActiveIndex(0); }}
            placeholder="搜索业务功能，例如：商品导入、退款、发货…"
            aria-label="搜索业务功能"
            className="h-14 min-w-0 flex-1 bg-transparent text-base outline-none placeholder:text-dim"
          />
          <kbd className="rounded border border-border px-1.5 py-0.5 text-[10px] text-dim">ESC</kbd>
        </div>
        <div className="max-h-[52vh] overflow-y-auto p-2" id="erp-search-results" role="listbox" aria-label="搜索结果">
          {matches.length === 0 ? (
            <div className="px-3 py-10 text-center text-sm text-dim">没有可访问的页面或动作</div>
          ) : matches.map((item, index) => (
            <button
              key={item.route}
              type="button"
              id={`erp-search-option-${index}`} role="option"
              aria-selected={index === activeIndex}
              className={`flex w-full items-center gap-3 rounded-lg px-3 py-3 text-left ${index === activeIndex ? "bg-accent/10 text-accent" : "hover:bg-surface"}`}
              onMouseEnter={() => setActiveIndex(index)}
              onClick={() => { navigate(item.route); onClose(); }}
            >
              
              <span className="min-w-0 flex-1">
                <span className="block text-sm font-medium">{item.label}</span>
                <span className="block truncate text-xs text-dim">{item.description ?? item.label}</span>
              </span>
              <span className="text-xs text-dim">{item.section}</span>
            </button>
          ))}
        </div>
        <div className="flex items-center justify-between border-t border-border bg-surface px-4 py-2 text-[11px] text-dim">
          <span>↑↓ 选择 · Enter 打开 · Esc 关闭</span>
          <Button variant="ghost" onClick={onClose}>关闭</Button>
        </div>
      </div>
    </div>
  );
}
