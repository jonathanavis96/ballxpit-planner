// A searchable building picker (a combobox): type to filter, arrow keys or the mouse to pick. The most useful buildings
// for this town come first with a short reason, then a divider and every other building A to Z.
import { useMemo, useRef, useState } from 'preact/hooks';
import { filterPick, type PickItem } from '../lib/buildPick';
import { BuildingIcon } from './Icon';

let nextId = 0;

export function BuildingPicker({ top, rest, onPick, disabled, label }: {
  top: PickItem[]; rest: PickItem[]; onPick: (type: string) => void; disabled?: boolean; label: string;
}) {
  const [q, setQ] = useState('');
  const [open, setOpen] = useState(false);
  const [hi, setHi] = useState(0);
  const id = useMemo(() => `bpick-${++nextId}`, []);
  const input = useRef<HTMLInputElement>(null);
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
      {open ? (
        <ul id={`${id}-list`} role="listbox" class="bpick-list" aria-label={label}>
          {a.length ? <li role="presentation" class="bpick-group">Most useful for your town</li> : null}
          {a.map((p, i) => opt(p, i))}
          {a.length && b.length ? <li role="separator" class="bpick-divider" /> : null}
          {b.length && a.length ? <li role="presentation" class="bpick-group">All buildings, A to Z</li> : null}
          {b.map((p, i) => opt(p, a.length + i))}
          {!items.length ? <li role="presentation" class="bpick-none">No building matches “{q}”.</li> : null}
        </ul>
      ) : null}
    </div>
  );
}
