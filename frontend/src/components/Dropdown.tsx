import { useEffect, useRef, useState } from "react";
import { ChevronDownIcon } from "./icons";

// The one custom dropdown (phase (f) unified the dashboard and upload
// copies). Keyboard: ArrowUp/Down move, Enter/Space pick, Escape closes;
// clicking outside closes; the menu flips up near the viewport bottom.
// With `id`, a hidden native <select> stays in the DOM as the state
// holder so a <label htmlFor> keeps its association (upload page).
export interface DropdownOption {
  value: string;
  label: string;
}

export function Dropdown(props: {
  value: string;
  options: DropdownOption[];
  onChange: (value: string) => void;
  className?: string;
  ariaLabel?: string;
  disabled?: boolean;
  id?: string;
}) {
  const { value, options, onChange, disabled } = props;
  const [open, setOpen] = useState(false);
  const [idx, setIdx] = useState(0);
  const [up, setUp] = useState(false);
  const wrapRef = useRef<HTMLSpanElement>(null);
  const btnRef = useRef<HTMLButtonElement>(null);
  const menuRef = useRef<HTMLDivElement>(null);

  const selected = options.find((o) => String(o.value) === String(value)) || options[0];

  useEffect(() => {
    if (!open) return;
    const onDocClick = (e: MouseEvent): void => {
      if (wrapRef.current && !wrapRef.current.contains(e.target as Node)) setOpen(false);
    };
    document.addEventListener("click", onDocClick);
    return () => document.removeEventListener("click", onDocClick);
  }, [open]);

  useEffect(() => {
    if (!open || !menuRef.current) return;
    const el = menuRef.current.children[idx] as HTMLElement | undefined;
    if (el) el.scrollIntoView?.({ block: "nearest" });  // jsdom has none
  }, [open, idx]);

  const openMenu = (): void => {
    if (disabled) return;
    const i = Math.max(0, options.findIndex((o) => String(o.value) === String(value)));
    setIdx(i);
    setOpen(true);
    requestAnimationFrame(() => {
      const m = menuRef.current;
      if (m && m.getBoundingClientRect().bottom > window.innerHeight - 8) setUp(true);
      else setUp(false);
    });
  };

  const pick = (o: DropdownOption): void => {
    onChange(o.value);
    setOpen(false);
    btnRef.current?.focus();
  };

  const onWrapKey = (e: React.KeyboardEvent): void => {
    if (!open) return;
    const items = options.length;
    if (e.key === "Escape") {
      e.preventDefault();
      setOpen(false);
      btnRef.current?.focus();
    } else if (e.key === "ArrowDown" || e.key === "ArrowUp") {
      e.preventDefault();
      setIdx((i) => (i + (e.key === "ArrowDown" ? 1 : -1) + items) % items);
    } else if (e.key === "Enter" || e.key === " ") {
      const o = options[idx];
      if (o) {
        e.preventDefault();
        pick(o);
      }
    }
  };

  return (
    <span
      className={"dd " + (props.className ?? "")}
      ref={wrapRef}
      onKeyDown={onWrapKey}
    >
      {props.id ? (
        <select
          id={props.id}
          value={value}
          onChange={(e) => onChange(e.target.value)}
        >
          {options.map((o) => (
            <option key={o.value} value={o.value}>
              {o.label}
            </option>
          ))}
        </select>
      ) : null}
      <button
        type="button"
        className="dd-btn"
        aria-haspopup="listbox"
        aria-expanded={open}
        aria-label={props.ariaLabel}
        disabled={disabled}
        ref={btnRef}
        onClick={() => {
          if (open) setOpen(false);
          else openMenu();
        }}
        onKeyDown={(e) => {
          if (
            (e.key === "ArrowDown" || e.key === "ArrowUp" || e.key === "Enter" || e.key === " ") &&
            !open
          ) {
            e.preventDefault();
            e.stopPropagation();
            openMenu();
          }
        }}
      >
        <span className="dd-label">{selected ? selected.label : ""}</span>
        <ChevronDownIcon />
      </button>
      {open ? (
        <div className={"dd-menu" + (up ? " up" : "")} role="listbox" ref={menuRef}>
          {options.map((o, i) => (
            <button
              key={String(o.value)}
              type="button"
              className={"dd-opt" + (i === idx ? " active" : "")}
              role="option"
              aria-selected={String(o.value) === String(value)}
              onClick={() => pick(o)}
            >
              <span className="tick">✓</span>
              <span className="dd-label">{o.label}</span>
            </button>
          ))}
        </div>
      ) : null}
    </span>
  );
}
