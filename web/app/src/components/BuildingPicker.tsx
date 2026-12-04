// A searchable building picker (a combobox): type to filter, arrow keys or the mouse to pick. The most useful buildings
// for this town come first with a short reason, then a divider and every other building A to Z. The list floats over the
// page (a portal on <body>, fixed to the input), so no panel crops it; it opens upward when there is no room below.
import { useLayoutEffect, useMemo, useRef, useState } from 'preact/hooks';
import { createPortal } from 'preact/compat';
import { filterPick, type PickItem } from '../lib/buildPick';
import { BuildingIcon } from './Icon';

let nextId = 0;

/** Room the list keeps from the window's edges, and the least height worth opening downward into. */
const EDGE = 8, GAP = 4, MIN_BELOW = 200, MAX_H = 320;

/** Where the list goes for an input at `r` in a window `vw` x `vh` (with `top` the first visible pixel below any sticky
 *  header): below when it fits (or has at least MIN_BELOW), else above when there is more room there. */
export function listPlace(r: { left: number; top: number; bottom: number; width: number }, vw: number, vh: number, top = 0) {
  const below = vh - r.bottom - GAP - EDGE, above = r.top - GAP - Math.max(EDGE, top);
  const up = below < Math.min(MAX_H, MIN_BELOW) && above > below;
  const width = Math.min(r.width, vw - 2 * EDGE);
  const left = Math.max(EDGE, Math.min(r.left, vw - EDGE - width));
  const maxHeight = Math.max(80, Math.min(MAX_H, up ? above : below));
  return up ? { left, width, maxHeight, up, bottom: vh - r.top + GAP } : { left, width, maxHeight, up, top: r.bottom + GAP };
}

export function BuildingPicker({ top, rest, onPick, disabled, label }: {
  top: PickItem[]; rest: PickItem[]; onPick: (type: string) => void; disabled?: boolean; label: string;
}) {
  const [q, setQ] = useState('');
  const [open, setOpen] = useState(false);
  const [hi, setHi] = useState(0);
  const id = useMemo(() => `bpick-${++nextId}`, []);
  const input = useRef<HTMLInputElement>(null);
  const [place, setPlace] = useState<ReturnType<typeof listPlace> | null>(null);
  // follow the input while the list is open: the page scrolls, the window resizes, the quick picks above it reflow
  useLayoutEffect(() => {
    if (!open) { setPlace(null); return; }
    const put = () => {
      const el = input.current;
      if (!el) return;
      const under = document.querySelector('.masthead')?.getBoundingClientRect().bottom ?? 0;
      setPlace(listPlace(el.getBoundingClientRect(), document.documentElement.clientWidth, window.innerHeight, under));
    };
    put();
    addEventListener('scroll', put, { capture: true, passive: true });
    addEventListener('resize', put);
    return () => { removeEventListener('scroll', put, { capture: true }); removeEventListener('resize', put); };
  }, [open]);
  const a = filterPick(top, q), b = filterPick(rest, q);
  const items = [...a, ...b];
  const pick = (p: PickItem | undefined) => {
    if (!p) return;
    onPick(p.type);
    setQ(''); setHi(0); setOpen(false);
  };
  const onKey = (e: KeyboardEvent) => {
    if (e.key === 'ArrowDown') { e.preventDefault(); setOpen(true); setHi((h) => Math.min(h + 1, items.length - 1)); }
    else if (e.key === 'ArrowUp') { e.preventDefault(); setHi((h) => Math.max(h - 1, 0)); }
    else if (e.key === 'Enter') { if (open && items.length) { e.preventDefault(); pick(items[hi]); } }
    else if (e.key === 'Escape') { setOpen(false); }
  };
  const opt = (p: PickItem, i: number) => (
    <li key={p.type} id={`${id}-${i}`} role="option" aria-selected={i === hi} class={`bpick-opt${i === hi ? ' is-hi' : ''}`}
      onMouseDown={(e) => { e.preventDefault(); pick(p); }} onMouseEnter={() => setHi(i)}>
      <BuildingIcon type={p.type} size={18} />
      <span class="bpick-name">{p.name}</span>
      {p.why ? <span class="bpick-why">{p.why}</span> : null}
    </li>
  );
  return (
    <div class={`bpick${open ? ' is-open' : ''}`}>
      <div class="bpick-quick">
        {[...top, ...rest].slice(0, 3).map((p) => (
          <button key={p.type} type="button" class="btn btn-s" disabled={disabled} title={p.why ? `${p.name}: ${p.why}` : p.name} aria-label={`Add ${p.name}`} onClick={() => onPick(p.type)}>
            <BuildingIcon type={p.type} size={28} /><span>{p.name}</span>
          </button>
        ))}
      </div>
      <input ref={input} type="text" role="combobox" aria-label={label} aria-expanded={open} aria-controls={`${id}-list`}
        aria-autocomplete="list" aria-activedescendant={open && items.length ? `${id}-${hi}` : undefined}
        placeholder="Type to find a building…" value={q} disabled={disabled} autoComplete="off"
        onInput={(e) => { setQ((e.currentTarget as HTMLInputElement).value); setHi(0); setOpen(true); }}
        onFocus={() => setOpen(true)} onClick={() => setOpen(true)} onBlur={() => setOpen(false)} onKeyDown={onKey} />
      {open && typeof document !== 'undefined' ? createPortal(
        <ul id={`${id}-list`} role="listbox" class={`bpick-list${place?.up ? ' is-up' : ''}`} aria-label={label}
          style={place ? { left: `${place.left}px`, width: `${place.width}px`, maxHeight: `${place.maxHeight}px`,
            ...(place.up ? { bottom: `${place.bottom}px` } : { top: `${place.top}px` }) } : { visibility: 'hidden' }}>
          {a.length ? <li role="presentation" class="bpick-group">Most useful for your town</li> : null}
          {a.map((p, i) => opt(p, i))}
          {a.length && b.length ? <li role="separator" class="bpick-divider" /> : null}
          {b.length && a.length ? <li role="presentation" class="bpick-group">All buildings, A to Z</li> : null}
          {b.map((p, i) => opt(p, a.length + i))}
          {!items.length ? <li role="presentation" class="bpick-none">No building matches “{q}”.</li> : null}
        </ul>,
        document.body,
      ) : null}
    </div>
  );
}
