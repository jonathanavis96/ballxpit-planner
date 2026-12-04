// The Characters page's blueprint names: each shows a card (the map's hover card) on hover, keyboard focus or a tap with
// what the building is and does, and for one not owned yet where it drops and what it costs to build.
import { Fragment } from 'preact';
import { useId, useLayoutEffect } from 'preact/hooks';
import { signal, useComputed } from '@preact/signals';
import { AD, bdef } from '../lib/appdata';
import { buildingDoes, type LevelParams } from '../lib/buildingDoes';
import { costWords, type Blueprint } from '../lib/characters';
import { useAsync } from '../lib/useAsync';
import { map } from '../state';
import { BuildingIcon } from './Icon';
import { HoverCard } from './MapView';

type Data = Record<string, { levels?: { params?: LevelParams }[]; units?: Record<string, string> }>;
let dataP: Promise<Data> | null = null;
let loaded: Data | null = null;
/** The game data's levels: a chunk of its own, fetched when the first card shows (and again after a failure). */
function gameData(): Promise<Data> {
  dataP ??= import('../data/gamedata.json').then((m) => (loaded = (m.default as unknown as { buildings: Data }).buildings));
  dataP.catch(() => { dataP = null; });
  return dataP;
}

/** Its size in tiles; a shape that does not fill its rectangle says how many tiles it covers. */
function sizeText(type: string): string | null {
  const fp = map.value?.defs[type]?.fp[0];
  if (fp) return `${fp.w} × ${fp.h} tiles${fp.cells.length < fp.w * fp.h ? ` (covers ${fp.cells.length})` : ''}`;
  const s = bdef(type)?.size;
  return s ? `${s[0]} × ${s[1]} tiles` : null;
}

export function BlueprintCard({ type, owned, data, failed }: { type: string; owned: boolean; data: Data | null; failed?: boolean }) {
  const d = bdef(type);
  if (!d) return null;
  const g = data?.[type];
  const does = buildingDoes(type, g?.levels?.map((l) => l.params ?? {}) ?? null, g?.units);
  const house = d.housesChar ? AD.characters[d.housesChar]?.name : null;
  const size = sizeText(type);
  const drops = d.blueprintLevels.map((l) => AD.biomes[l] ?? l).join(' or ');
  return (
    <div class="card-body bp-card">
      <div class="card-head">
        <span class="card-icon"><BuildingIcon type={type} size={32} /></span>
        <div class="card-id">
          <p class="card-title">{d.name}</p>
          <p class="card-meta">{[house ? `House of ${house}` : null, size].filter(Boolean).join(' · ')}</p>
        </div>
      </div>
      <p class="card-does">{does.text ? `${does.text}${does.steps ? ` (${does.steps})` : ''}.`
        : !data ? (failed ? 'The building data did not load. Check your connection, then point at the name again.' : 'Reading…') : `The game's data does not describe it${does.values ? `; its level values are ${does.values}` : ''}.`}</p>
      {owned ? null : (
        <ul class="card-facts">
          {drops ? <li>Drops in {drops}</li> : null}
          <li>Costs {costWords(d.buildCost)} to build</li>
        </ul>
      )}
    </div>
  );
}

interface Shown { type: string; px: number; py: number; by: 'point' | 'focus' | 'tap' }
/** The one card on the page, and the list of names it belongs to: two lists never show two. */
const card = signal<(Shown & { list: string }) | null>(null);

/** Blueprint names, commas between them. */
export function BlueprintNames({ list, owned }: { list: Blueprint[]; owned: boolean }) {
  const id = useId();
  // computed: a list whose card it is not does not render again for every move
  const shown = useComputed(() => (card.value?.list === id ? card.value : null)).value;
  const setShown = (v: Shown | null | ((s: Shown | null) => Shown | null)) => {
    const was = card.peek()?.list === id ? card.peek() : null;
    const now = typeof v === 'function' ? v(was) : v;
    if (now !== was) card.value = now ? { ...now, list: id } : null;
  };
  const data = useAsync(() => (shown ? gameData() : null), [shown != null]);
  // the card never sticks: a scroll, Escape, a press elsewhere, the window losing focus (from the moment it shows: a layout
  // effect, so a press in the same instant counts)
  useLayoutEffect(() => {
    if (!shown) return;
    const clear = () => setShown(null);
    const esc = (e: KeyboardEvent) => { if (e.key === 'Escape') clear(); };
    const press = (e: PointerEvent) => { if (!(e.target as Element).closest('.bp-name')) clear(); };
    // a card from keyboard focus goes with its name: focusing one that is off screen scrolls the page to it
    const scroll = () => {
      const el = document.activeElement;
      if (card.peek()?.by !== 'focus' || !el?.classList.contains('bp-name')) { clear(); return; }
      const r = el.getBoundingClientRect();
      if (r.bottom < 0 || r.top > innerHeight) clear();
      else setShown((s) => (s ? { ...s, px: r.left, py: r.bottom - 8 } : s));
    };
    addEventListener('scroll', scroll, { capture: true, passive: true });
    addEventListener('keydown', esc);
    addEventListener('pointerdown', press);
    addEventListener('blur', clear);
    return () => {
      removeEventListener('scroll', scroll, { capture: true } as EventListenerOptions);
      removeEventListener('keydown', esc);
      removeEventListener('pointerdown', press);
      removeEventListener('blur', clear);
    };
  }, [shown != null]);
  useLayoutEffect(() => () => { if (card.peek()?.list === id) card.value = null; }, []);
  const under = (el: Element, type: string, by: Shown['by']): Shown => {
    const r = el.getBoundingClientRect();
    return { type, px: r.left, py: r.bottom - 8, by };
  };
  return (
    <>
      {list.map((b, i) => (
        <Fragment key={b.type}><span class="bp-item">
          <button type="button" class="bp-name" aria-expanded={shown?.type === b.type} aria-describedby={shown?.type === b.type ? id : undefined}
            onPointerEnter={(e) => { if (e.pointerType !== 'touch') setShown({ type: b.type, px: e.clientX, py: e.clientY, by: 'point' }); }}
            onPointerMove={(e) => { if (e.pointerType !== 'touch') setShown({ type: b.type, px: e.clientX, py: e.clientY, by: 'point' }); }}
            onPointerLeave={(e) => { if (e.pointerType !== 'touch') setShown((s) => (s?.by === 'point' ? null : s)); }}
            onFocus={(e) => { if (e.currentTarget.matches(':focus-visible')) setShown(under(e.currentTarget, b.type, 'focus')); }}
            onBlur={() => setShown((s) => (s?.type === b.type && s.by !== 'point' ? null : s))}
            onClick={(e) => {
              // a tap shows it, a second tap puts it away (a mouse's click leaves the hover card as it is)
              const el = e.currentTarget;
              setShown((s) => (s?.by === 'point' ? s : s?.type === b.type && s.by === 'tap' ? null : under(el, b.type, 'tap')));
            }}>{b.name}</button>{i < list.length - 1 ? ',' : ''}</span>{' '}</Fragment>
      ))}
      {shown ? <HoverCard px={shown.px} py={shown.py}><div id={id}><BlueprintCard type={shown.type} owned={owned} data={loaded ?? data.value} failed={data.error != null} /></div></HoverCard> : null}
    </>
  );
}
