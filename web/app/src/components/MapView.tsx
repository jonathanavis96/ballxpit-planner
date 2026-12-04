import type { ComponentChildren, VNode } from 'preact';
import { createPortal } from 'preact/compat';
import { useEffect, useLayoutEffect, useMemo, useRef, useState } from 'preact/hooks';
import type { BuildingView, Cell, Layout, MapInfo, Relations, Rot } from '../engine';
import { bdef } from '../lib/appdata';
import { pinRadius, placePins, renderedPxPerTile, type Pin } from '../lib/pins';
import { fitsAt } from '../lib/placement';
import { AIM_MAX_DEG, AIM_MIN_DEG } from '../lib/aimReach';
import { bbox, cellsAt, centre, farPoint, key, roleColour, viewBox, type AimGuide, type Callout, type Layers, type Pose } from '../lib/scene';
import { BuildingIcon } from './Icon';

export interface Overlays { reach: boolean; aura: boolean; launch: boolean; covered: boolean }

export interface SceneProps {
  map: MapInfo;
  buildings: BuildingView[];
  relations?: Relations | null;
  overlays: Overlays;
  layers?: Layers;
  whole?: boolean;
  selected?: number | null;
  onSelect?: (id: number | null) => void;
  /** editable when given: called with a building's new position */
  onMove?: (id: number, pos: { x: number; y: number; rot: Rot }) => void;
  onDragPreview?: (layout: Layout | null) => void;
  layout?: Layout;
  label: string;
  /** smaller lettering, no coordinates (side-by-side replays, phone) */
  compact?: boolean;
}

/** Outline of a set of cells as SVG path segments along edges not shared with another cell of the set. */
function outline(cells: Cell[], X: (x: number) => number, Y: (y: number) => number): string {
  const set = new Set(cells.map(([x, y]) => key(x, y)));
  let d = '';
  for (const [x, y] of cells) {
    if (!set.has(key(x, y - 1))) d += `M${X(x)} ${Y(y)}H${X(x + 1)}`;
    if (!set.has(key(x, y + 1))) d += `M${X(x)} ${Y(y + 1)}H${X(x + 1)}`;
    if (!set.has(key(x - 1, y))) d += `M${X(x)} ${Y(y)}V${Y(y + 1)}`;
    if (!set.has(key(x + 1, y))) d += `M${X(x + 1)} ${Y(y)}V${Y(y + 1)}`;
  }
  return d;
}

/** One filled path for a set of cells (union of unit squares). */
function fillPath(cells: Cell[], X: (x: number) => number, Y: (y: number) => number): string {
  return cells.map(([x, y]) => `M${X(x)} ${Y(y + 1)}h1v1h-1z`).join('');
}

/** Largest solid rectangle of a building's cells (irregular footprints): where its icon and name go. */
function labelBox(cells: Cell[]): { cx: number; cy: number; w: number; h: number } {
  const set = new Set(cells.map(([x, y]) => key(x, y)));
  const [x0, y0, x1e, y1e] = bbox(cells);
  const x1 = x1e - 1, y1 = y1e - 1;
  let best = { cx: (x0 + x1 + 1) / 2, cy: (y0 + y1 + 1) / 2, w: 1, h: 1, score: -1 };
  for (let ax = x0; ax <= x1; ax++) for (let ay = y0; ay <= y1; ay++) {
    for (let bx = ax; bx <= x1; bx++) for (let by = ay; by <= y1; by++) {
      let solid = true;
      for (let x = ax; x <= bx && solid; x++) for (let y = ay; y <= by; y++) if (!set.has(key(x, y))) { solid = false; break; }
      if (!solid) continue;
      const w = bx - ax + 1, h = by - ay + 1;
      const score = w * h * 10 + w;
      if (score > best.score) best = { cx: (ax + bx + 1) / 2, cy: (ay + by + 1) / 2, w, h, score };
    }
  }
  return best;
}

/** The name, fitted into the room left under the icon: one line, two lines, or nothing (the card has it). */
function fitName(name: string, w: number, room: number): { lines: string[]; size: number } | null {
  const per = 0.48;
  const fits = (lines: string[], size: number) => Math.max(...lines.map((l) => l.length)) * per * size <= w - 0.18;
  const words = name.split(' ');
  const two = words.length > 1 ? [words.slice(0, Math.ceil(words.length / 2)).join(' '), words.slice(Math.ceil(words.length / 2)).join(' ')] : null;
  for (const size of [0.34, 0.3, 0.26]) if (room >= size * 1.1 && fits([name], size)) return { lines: [name], size };
  if (two) for (const size of [0.3, 0.26, 0.23]) if (room >= size * 2.2 && fits(two, size)) return { lines: two, size };
  for (const size of [0.23, 0.2]) if (room >= size * 1.1 && fits([name], size)) return { lines: [name], size };
  return null;
}

const ROLE_LABEL: Record<string, string> = {
  resource: 'resource tile', workstation: 'workstation', house: 'house', aura: 'house with an aura',
  wall: 'building', scaffold: 'building under construction',
};

/** The transform of a building drawn with an animation pose (c: its centre in the map's own units); also set directly
 *  by the start page's intro (components/Intro.tsx), which moves buildings without drawing the map again. */
export function poseTransform(p: Pose | undefined, c: [number, number]): string | undefined {
  if (!p || (!p.dx && !p.dy && !p.angle && !p.lift)) return undefined;
  const s = 1 + 0.1 * p.lift;
  return `translate(${p.dx} ${-p.dy}) rotate(${p.angle} ${c[0]} ${c[1]}) translate(${c[0]} ${c[1]}) scale(${s}) translate(${-c[0]} ${-c[1]})`;
}

let mapSeq = 0;

/** Renders what it is given. A <Keep> vnode handed back unchanged on the next render is skipped whole by Preact (it
 *  compares component vnodes by identity), so the parts of the map that did not change cost nothing to draw again: the
 *  harvest replays redraw the map every animation frame, and most of it stands still. */
function Keep({ children }: { children: ComponentChildren }) { return <>{children}</>; }
const sameSig = (a: readonly unknown[], b: readonly unknown[]) => a.length === b.length && a.every((x, i) => Object.is(x, b[i]));

/** Event handlers for one building that stay the same between renders (a kept building's vnode holds on to them): each
 *  reads the map's latest handlers and the building as last drawn from `live` when it runs. */
interface BldHandlers {
  down: (e: PointerEvent) => void; key: (e: KeyboardEvent) => void; hover: (e: PointerEvent) => void; leave: () => void; focus: () => void;
}
interface Live {
  drawn: Map<number, BuildingView>;
  onDown: (b: BuildingView) => (e: PointerEvent) => void;
  onKey: (b: BuildingView) => (e: KeyboardEvent) => void;
  pointHover: (b: BuildingView) => (e: PointerEvent) => void;
  leave: (id: number) => () => void;
  onSelect?: (id: number | null) => void;
}

export function MapView(p: SceneProps) {
  const { map } = p;
  // ids unique to this map: url(#id) resolves to the first match in the page, and a hidden map's defs draw nothing
  const uid = useMemo(() => `m${++mapSeq}-`, []);
  const L = p.layers ?? {};
  const svgRef = useRef<SVGSVGElement>(null);
  const [drag, setDrag] = useState<{ id: number; dx: number; dy: number; x: number; y: number; rot: Rot; moved: boolean } | null>(null);
  // the card under the pointer; `at` is where the building stood, so a card never outlives a move (undo, a drop)
  const [hover, setHover] = useState<{ id: number; px: number; py: number; at: string } | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const live = useRef<Live | null>(null);
  const handlers = useRef(new Map<number, BldHandlers>());
  const handlersFor = (id: number): BldHandlers => {
    let h = handlers.current.get(id);
    if (!h) {
      const b = () => live.current!.drawn.get(id);
      h = {
        down: (e) => { const x = b(); if (x) live.current!.onDown(x)(e); },
        key: (e) => { const x = b(); if (x) live.current!.onKey(x)(e); },
        hover: (e) => { const x = b(); if (x) live.current!.pointHover(x)(e); },
        leave: () => live.current!.leave(id)(),
        focus: () => live.current!.onSelect?.(id),
      };
      handlers.current.set(id, h);
    }
    return h;
  };
  /** each building's last drawn group and what it was drawn from */
  const kept = useRef(new Map<number, { sig: unknown[]; v: VNode }>());

  const owned = useMemo(() => new Set(map.tiles.map(([x, y]) => key(x, y))), [map]);
  const view = useMemo(() => viewBox(map, p.whole), [map, p.whole]);
  const M = p.compact ? 0.35 : 1.05;
  const X = (x: number) => x - view.x0 + M;
  const Y = (y: number) => view.y1 - y + 0.3;
  const vw = view.x1 - view.x0 + M + 0.35, vh = view.y1 - view.y0 + 0.3 + (p.compact ? 0.9 : 1.25);

  const byId = useMemo(() => new Map(p.buildings.map((b) => [b.id, b])), [p.buildings]);

  // owned land only, never over another building (planned ones included: lib/placement)
  const fits = (id: number, cells: Cell[]) => fitsAt(id, cells, p.buildings, owned);

  useEffect(() => {
    if (!p.onDragPreview || !p.layout) return;
    if (!drag || !drag.moved) { p.onDragPreview(null); return; }
    const b = byId.get(drag.id);
    if (!b || !fits(drag.id, cellsAt(map, b, drag.x, drag.y, drag.rot))) { p.onDragPreview(null); return; }
    p.onDragPreview({ ...p.layout, [drag.id]: { x: drag.x, y: drag.y, rot: drag.rot } });
  }, [drag?.x, drag?.y, drag?.rot, drag?.moved]);

  const toTile = (e: PointerEvent): [number, number] => {
    const svg = svgRef.current!;
    const pt = svg.createSVGPoint();
    pt.x = e.clientX; pt.y = e.clientY;
    const q = pt.matrixTransform(svg.getScreenCTM()!.inverse());
    return [Math.floor(q.x - M + view.x0), Math.floor(view.y1 + 0.3 - q.y)];
  };

  const editable = !!p.onMove;
  const onDown = (b: BuildingView) => (e: PointerEvent) => {
    p.onSelect?.(b.id);
    if (!editable) return;
    const [tx, ty] = toTile(e);
    (e.currentTarget as Element).setPointerCapture(e.pointerId);
    setDrag({ id: b.id, dx: tx - b.x, dy: ty - b.y, x: b.x, y: b.y, rot: b.rot, moved: false });
    e.preventDefault();
  };
  const onMoveEvt = (e: PointerEvent) => {
    if (!drag) return;
    const [tx, ty] = toTile(e);
    const x = tx - drag.dx, y = ty - drag.dy;
    if (x !== drag.x || y !== drag.y) setDrag({ ...drag, x, y, moved: true });
  };
  const onUp = () => {
    if (!drag) return;
    const b = byId.get(drag.id);
    if (b && drag.moved) {
      if (fits(drag.id, cellsAt(map, b, drag.x, drag.y, drag.rot))) p.onMove!(drag.id, { x: drag.x, y: drag.y, rot: drag.rot });
      else setNotice(`${b.name} can't go there: it would overlap another building or leave your land. It went back.`);
    }
    setDrag(null);
  };

  useEffect(() => {
    if (!drag) return;
    const k = (e: KeyboardEvent) => {
      if (e.key === 'r' || e.key === 'R') { setDrag({ ...drag, rot: ((drag.rot + 1) % 4) as Rot, moved: true }); e.preventDefault(); e.stopPropagation(); }
      if (e.key === 'Escape') setDrag(null);
    };
    addEventListener('keydown', k, true);
    return () => removeEventListener('keydown', k, true);
  }, [drag]);
  // the hover card never sticks: it goes on a scroll anywhere, Escape, the window losing focus or the tab hiding
  useEffect(() => {
    if (!hover) return;
    const clear = () => setHover(null);
    const esc = (e: KeyboardEvent) => { if (e.key === 'Escape') clear(); };
    const hidden = () => { if (document.visibilityState === 'hidden') clear(); };
    addEventListener('scroll', clear, { capture: true, passive: true });
    addEventListener('keydown', esc);
    addEventListener('blur', clear);
    document.addEventListener('visibilitychange', hidden);
    return () => {
      removeEventListener('scroll', clear, { capture: true } as EventListenerOptions);
      removeEventListener('keydown', esc);
      removeEventListener('blur', clear);
      document.removeEventListener('visibilitychange', hidden);
    };
  }, [hover != null]);
  useEffect(() => { if (notice) { const t = setTimeout(() => setNotice(null), 5000); return () => clearTimeout(t); } }, [notice]);

  const tryPlace = (b: BuildingView, x: number, y: number, rot: Rot) => {
    if (fits(b.id, cellsAt(map, b, x, y, rot))) p.onMove!(b.id, { x, y, rot });
    else setNotice(`No room to move ${b.name} there.`);
  };
  const onKey = (b: BuildingView) => (e: KeyboardEvent) => {
    if (e.key === 'Enter' || e.key === ' ') { p.onSelect?.(b.id); e.preventDefault(); return; }
    if (!editable) return;
    const step: Record<string, [number, number]> = { ArrowLeft: [-1, 0], ArrowRight: [1, 0], ArrowUp: [0, 1], ArrowDown: [0, -1] };
    if (step[e.key]) { p.onSelect?.(b.id); tryPlace(b, b.x + step[e.key][0], b.y + step[e.key][1], b.rot); e.preventDefault(); }
  };

  const rel = p.relations;
  const covered = new Set<number>();
  rel?.ranges.forEach((r) => { if (r.kind === 'harvest') r.reach.forEach((i) => covered.add(i)); });
  const showRange = (kind: string) => (kind === 'harvest' ? p.overlays.reach : p.overlays.aura);
  const ranges = (rel?.ranges ?? []).filter((r) => showRange(r.kind) || r.id === p.selected);
  const focus = new Set(L.focus ?? []);

  const drawn = p.buildings.map((b) => (drag && drag.id === b.id ? { ...b, x: drag.x, y: drag.y, rot: drag.rot, cells: cellsAt(map, b, drag.x, drag.y, drag.rot) } : b));
  // lifted buildings go last so they pass over the others
  const order = [...drawn].sort((a, b) => (L.poses?.get(a.id)?.lift ?? 0) - (L.poses?.get(b.id)?.lift ?? 0) || (a.id === drag?.id ? 1 : 0) - (b.id === drag?.id ? 1 : 0));
  // a building no longer drawn (another save, a dismantle) lets go of its kept group and handlers
  if (kept.current.size > order.length) {
    const ids = new Set(order.map((b) => b.id));
    for (const id of kept.current.keys()) if (!ids.has(id)) { kept.current.delete(id); handlers.current.delete(id); }
  }

  // the ground (patterns, rock, land, tiles, the land's edge) changes only with the map and its frame
  const ground = useMemo(() => {
    const chunks = map.chunks.filter((c) => {
      const x0 = c.cx * 8, y0 = c.cy * 6;
      return x0 < view.x1 && x0 + 8 > view.x0 && y0 < view.y1 && y0 + 6 > view.y0;
    });
    return (
      <Keep>
        <defs>
          <pattern id={`${uid}pt-rock`} width="0.5" height="0.5" patternUnits="userSpaceOnUse" patternTransform="rotate(45)">
            <rect width="0.5" height="0.5" fill="var(--rock)" />
            <line x1="0" y1="0" x2="0" y2="0.5" stroke="var(--rock-line)" stroke-width="0.12" />
          </pattern>
          <pattern id={`${uid}pt-wheat`} width="0.25" height="1" patternUnits="userSpaceOnUse">
            <rect width="0.08" height="1" fill="rgba(80,50,0,0.22)" />
          </pattern>
          <pattern id={`${uid}pt-forest`} width="0.5" height="0.5" patternUnits="userSpaceOnUse">
            <circle cx="0.13" cy="0.15" r="0.1" fill="rgba(10,40,10,0.35)" /><circle cx="0.38" cy="0.4" r="0.08" fill="rgba(200,255,170,0.12)" />
          </pattern>
          <pattern id={`${uid}pt-stone`} width="0.6" height="0.6" patternUnits="userSpaceOnUse">
            <rect x="0.05" y="0.08" width="0.14" height="0.1" fill="rgba(0,0,0,0.25)" /><rect x="0.35" y="0.36" width="0.12" height="0.09" fill="rgba(255,255,255,0.14)" />
          </pattern>
          <pattern id={`${uid}pt-scaffold`} width="0.36" height="0.36" patternUnits="userSpaceOnUse" patternTransform="rotate(-45)">
            <line x1="0" y1="0" x2="0" y2="0.36" stroke="rgba(255,220,160,0.45)" stroke-width="0.07" />
          </pattern>
          <filter id={`${uid}lift`} x="-20%" y="-20%" width="140%" height="160%">
            <feDropShadow dx="0" dy="0.12" stdDeviation="0.08" flood-color="#000" flood-opacity="0.65" />
          </filter>
          <filter id={`${uid}lift-hi`} x="-30%" y="-30%" width="160%" height="180%">
            <feDropShadow dx="0.1" dy="0.5" stdDeviation="0.22" flood-color="#000" flood-opacity="0.7" />
          </filter>
          <marker id={`${uid}arrowhead`} viewBox="0 0 10 10" refX="6" refY="5" markerWidth="4" markerHeight="4" orient="auto-start-reverse">
            <path d="M0 0L10 5L0 10z" fill="var(--ember)" />
          </marker>
        </defs>

        {/* the pit: rock everywhere, dirt where the town is */}
        <rect x="0" y="0" width={vw} height={vh} fill={`url(#${uid}pt-rock)`} />
        {chunks.filter((c) => c.owned).map((c) => (
          <rect key={`c${c.cx},${c.cy}`} x={X(Math.max(c.cx * 8, view.x0))} y={Y(Math.min(c.cy * 6 + 6, view.y1))}
            width={Math.min(c.cx * 8 + 8, view.x1) - Math.max(c.cx * 8, view.x0)} height={Math.min(c.cy * 6 + 6, view.y1) - Math.max(c.cy * 6, view.y0)}
            class="land" />
        ))}
        {/* every tile square as one path: the same picture as a rect per tile, in one element instead of hundreds */}
        <g class="grid" aria-hidden="true">
          <path d={map.tiles.map(([x, y]) => `M${+(X(x) + 0.03).toFixed(3)} ${+(Y(y + 1) + 0.03).toFixed(3)}h0.94v0.94h-0.94z`).join('')} class="tile" />
        </g>
        <path d={outline(map.tiles, X, Y)} class="land-edge" />
      </Keep>
    );
  }, [map, view, M, uid, vw, vh]);

  const spot = (b: BuildingView) => `${b.x},${b.y},${b.rot}`;
  const hovered = hover ? byId.get(hover.id) : undefined;
  const hoverB = hovered && spot(hovered) === hover!.at ? hovered : undefined;
  // a mouse or pen shows the card; a finger selects (the side panel shows the card) and never leaves one behind
  const pointHover = (b: BuildingView) => (e: PointerEvent) => {
    if (e.pointerType === 'touch') { setHover(null); return; }
    if (!drag) setHover({ id: b.id, px: e.clientX, py: e.clientY, at: spot(b) });
  };
  const leave = (id: number) => () => setHover((h) => (h && h.id === id ? null : h));
  const inRangeOf = (id: number) => {
    const r = rel?.ranges.find((q) => q.id === id);
    if (!r || !r.reach.length) return null;
    const names = new Map<string, number>();
    r.reach.forEach((i) => { const n = byId.get(i)?.name; if (n) names.set(n, (names.get(n) ?? 0) + 1); });
    return [...names].map(([n, c]) => (c > 1 ? `${n} ×${c}` : n)).join(', ');
  };

  live.current = { drawn: new Map(drawn.map((b) => [b.id, b])), onDown, onKey, pointHover, leave, onSelect: p.onSelect };

  const ballR = p.compact ? 0.2 : 0.17;
  // the pins keep a readable size on screen however small the map is drawn
  const [pxPerTile, setPxPerTile] = useState<number | null>(null);
  const hasPins = !!L.callouts?.length;
  useEffect(() => {
    const svg = svgRef.current;
    if (!hasPins || !svg || typeof ResizeObserver === 'undefined') return;
    // the drawn scale, not the box width: a height-capped map is drawn smaller than its box is wide
    const measure = () => setPxPerTile(renderedPxPerTile(svg.getBoundingClientRect(), vw, vh));
    const ro = new ResizeObserver(measure);
    ro.observe(svg);
    measure();
    return () => ro.disconnect();
  }, [hasPins, vw, vh]);
  const pinR = pinRadius(pxPerTile);
  const pins = useMemo(() => placePins(L.callouts ?? [], p.buildings, pinR, view), [L.callouts, p.buildings, pinR, view]);
  // the launch marker (or the aiming guide's stand) sits on the x axis: the tile numbers under it make way
  const markX = !p.compact ? (L.guide ? L.guide.stand[0] : L.launchX ?? map.launch?.x) : undefined;

  return (
    <div class={`map${p.compact ? ' is-compact' : ''}`} onPointerMove={onMoveEvt} onPointerUp={onUp} onPointerLeave={() => setHover(null)}
      onPointerCancel={() => setHover(null)}>
      <svg ref={svgRef} viewBox={`0 0 ${vw} ${vh}`} role="group" aria-label={p.label} class={drag ? 'is-dragging' : ''}>
        {ground}

        {!p.compact ? (
          <g class="coords" aria-hidden="true">
            {Array.from({ length: view.x1 - view.x0 }, (_, i) => (
              markX != null && Math.abs(view.x0 + i + 0.5 - markX) < 0.85 ? null
                : <text key={`tx${i}`} x={X(view.x0 + i) + 0.5} y={Y(view.y0) + 0.55}>{view.x0 + i}</text>
            ))}
            {Array.from({ length: view.y1 - view.y0 }, (_, i) => (
              <text key={`ty${i}`} x={X(view.x0) - 0.22} y={Y(view.y0 + i) - 0.38} class="y">{view.y0 + i}</text>
            ))}
          </g>
        ) : null}

        <g class="ranges">
          {ranges.map((r) => (
            <rect key={`r${r.id}`} x={X(r.box[0])} y={Y(r.box[3])} width={r.box[2] - r.box[0]} height={r.box[3] - r.box[1]}
              class={`range range-${r.kind}${r.id === p.selected ? ' is-selected' : ''}`} />
          ))}
        </g>

        <g class="ghosts" aria-hidden="true">
          {(L.ghosts ?? []).map((g) => <path key={`${g.kind}${g.id}`} d={outline(g.cells, X, Y)} class={`ghost ghost-${g.kind}`} />)}
          {(L.ghosts ?? []).filter((g) => g.kind !== 'was').map((g) => <path key={`f${g.id}`} d={fillPath(g.cells, X, Y)} class={`ghost-fill ghost-${g.kind}`} />)}
        </g>

        <g class="buildings">
          {order.map((b) => {
            const pose = L.poses?.get(b.id);
            const dragging = drag?.id === b.id;
            const bad = dragging && drag!.moved && !fits(b.id, b.cells);
            const stock = L.stock?.get(b.id);
            const built = L.built?.get(b.id);
            const uncovered = !!(p.overlays.covered && b.role === 'resource' && rel && !covered.has(b.id) && !b.planned);
            // everything the group below is drawn from: when none of it changed, the last one is kept as it is
            const sig = [b, pose?.dx, pose?.dy, pose?.angle, pose?.lift, pose?.opacity, dragging, bad, stock, built, uncovered,
              p.selected === b.id, focus.has(b.id), !!p.onSelect, p.compact, view, M, uid];
            const was = kept.current.get(b.id);
            if (was && sameSig(was.sig, sig)) return was.v;
            const lb = labelBox(b.cells);
            const d = bdef(b.type);
            const c = centre(b.cells);
            const cs: [number, number] = [X(c[0]), Y(c[1])];
            const empty = stock != null && stock <= 0;
            const h = handlersFor(b.id);
            const iconSize = Math.min(0.82, lb.h * 0.62, lb.w * 0.62) * (p.compact ? 1.1 : 1);
            const iconTop = Y(lb.cy) - (lb.h >= 1.6 || lb.w >= 2 ? iconSize * 0.75 : iconSize / 2);
            const roomUnder = (lb.h - (iconSize + 0.12)) + (lb.h < 1.6 && lb.w >= 2 ? 0 : 0);
            const name = p.compact || lb.w * lb.h < 2 ? null : fitName(b.name, lb.w, lb.h >= 1.6 ? lb.h / 2 - iconSize * 0.25 : Math.max(0, roomUnder - 0.08));
            const sideName = !p.compact && !name && lb.w >= 2.5 && lb.h < 1.6 ? fitName(b.name, lb.w - iconSize - 0.15, lb.h) : null;
            const cls = ['bld', `role-${b.role}`, b.planned ? 'is-planned' : '', b.state === 'kUpgrading' ? 'is-upgrading' : '',
              p.selected === b.id ? 'is-selected' : '', focus.has(b.id) ? 'is-focus' : '', dragging ? 'is-dragging' : '', bad ? 'is-bad' : '',
              empty ? 'is-empty' : '', pose && pose.lift > 0.01 ? 'is-lifted' : '',
              uncovered ? 'is-uncovered' : ''].join(' ');
            const fill = roleColour(b, d?.resource);
            const pat = b.role === 'resource' ? (d?.resource === 'kWheat' ? `url(#${uid}pt-wheat)` : d?.resource === 'kWood' ? `url(#${uid}pt-forest)` : `url(#${uid}pt-stone)`) : null;
            const iconX = sideName ? X(lb.cx) - (iconSize + 0.1 + sideName.lines[0].length * 0.48 * sideName.size) / 2 : X(lb.cx) - iconSize / 2;
            const v = (
              <Keep key={b.id}>
              <g data-id={b.id} class={cls} tabIndex={p.onSelect ? 0 : -1} role={p.onSelect ? 'button' : 'img'}
                aria-label={`${b.name}, level ${b.lvl + 1}${b.state === 'kScaffold' ? ', under construction' : ''}, at ${b.x},${b.y}`}
                transform={poseTransform(pose, cs)} style={pose?.opacity != null ? { opacity: pose.opacity } : undefined}
                filter={pose && pose.lift > 0.01 ? `url(#${uid}lift-hi)` : `url(#${uid}lift)`}
                onPointerDown={h.down as never} onKeyDown={h.key as never}
                onPointerEnter={h.hover as never} onPointerMove={h.hover as never} onPointerLeave={h.leave}
                onFocus={h.focus}>
                <path d={fillPath(b.cells, X, Y)} style={{ fill, opacity: stock != null ? 0.35 + 0.65 * Math.max(0, Math.min(1, stock)) : undefined }} class="cell" />
                {pat ? <path d={fillPath(b.cells, X, Y)} fill={pat} class="tex" style={stock != null ? { opacity: 0.3 + 0.7 * Math.max(0, Math.min(1, stock)) } : undefined} /> : null}
                {(b.state === 'kScaffold' || b.role === 'scaffold') ? <path d={fillPath(b.cells, X, Y)} fill={`url(#${uid}pt-scaffold)`} /> : null}
                <path d={outline(b.cells, X, Y)} class="edge" />
                {built != null ? (() => {
                  const [x0, y0, x1] = bbox(b.cells);
                  return <g class="build-bar"><rect x={X(x0) + 0.12} y={Y(y0) - 0.24} width={x1 - x0 - 0.24} height="0.12" class="bb-track" /><rect x={X(x0) + 0.12} y={Y(y0) - 0.24} width={(x1 - x0 - 0.24) * Math.min(1, built)} height="0.12" class="bb-fill" /></g>;
                })() : null}
                <BuildingIcon type={b.type} x={iconX} y={iconTop} size={iconSize} />
                {name ? name.lines.map((l, i) => (
                  <text key={i} x={X(lb.cx)} y={iconTop + iconSize + 0.08 + name.size * 0.82 + i * name.size * 1.02} style={{ fontSize: `${name.size}px` }} class="name">{l}</text>
                )) : null}
                {sideName ? <text x={iconX + iconSize + 0.1} y={Y(lb.cy) + sideName.size * 0.33} style={{ fontSize: `${sideName.size}px` }} class="name name-side">{sideName.lines[0]}</text> : null}
                {d && d.maxLevel > 1 && !b.planned && b.state !== 'kScaffold' && !p.compact ? (() => {
                  const [, , x1, y1] = bbox(b.cells);
                  return <g class="lvl-pip"><rect x={X(x1) - 0.42} y={Y(y1) + 0.06} width="0.36" height="0.3" /><text x={X(x1) - 0.24} y={Y(y1) + 0.29}>{b.lvl + 1}</text></g>;
                })() : null}
              </g>
              </Keep>
            );
            kept.current.set(b.id, { sig, v });
            return v;
          })}
        </g>

        {/* reach lines from the selected building */}
        {p.selected != null && rel ? (
          <g class="reach-lines" aria-hidden="true">
            {(rel.ranges.find((r) => r.id === p.selected)?.reach ?? []).map((t) => {
              const sb = byId.get(p.selected!), tb = byId.get(t);
              if (!sb || !tb) return null;
              const [ax, ay] = centre(sb.cells), [bx, by] = centre(tb.cells);
              return <line key={t} x1={X(ax)} y1={Y(ay)} x2={X(bx)} y2={Y(by)} />;
            })}
          </g>
        ) : null}

        {p.overlays.launch && rel && !L.aim && !L.guide ? (
          <g class="rays" aria-hidden="true">
            {rel.rays.map((r, i) => (
              <g key={i} class={r.alt ? 'ray alt' : 'ray'}>
                <line x1={X(r.from[0])} y1={Y(r.from[1])} x2={X(r.to[0])} y2={Y(r.to[1])} />
                <circle cx={X(r.to[0])} cy={Y(r.to[1])} r="0.14" />
              </g>
            ))}
          </g>
        ) : null}

        {L.aim ? (
          <g class="aim" aria-hidden="true">
            {L.aim.window ? (() => {
              const [fx, fy] = L.aim.from;
              const len = Math.hypot(L.aim.to[0] - fx, L.aim.to[1] - fy);
              const a0 = (L.aim.angleDeg + L.aim.window[0]) * Math.PI / 180, a1 = (L.aim.angleDeg + L.aim.window[1]) * Math.PI / 180;
              return <path d={`M${X(fx)} ${Y(fy)}L${X(fx + Math.cos(a0) * len)} ${Y(fy + Math.sin(a0) * len)}L${X(fx + Math.cos(a1) * len)} ${Y(fy + Math.sin(a1) * len)}Z`} class="aim-fan" />;
            })() : null}
            <line x1={X(L.aim.from[0])} y1={Y(L.aim.from[1])} x2={X(L.aim.to[0])} y2={Y(L.aim.to[1])} class="aim-line" />
            <circle cx={X(L.aim.to[0])} cy={Y(L.aim.to[1])} r="0.16" class="aim-hit" />
          </g>
        ) : null}

        {L.guide ? <GuideLayer g={L.guide} view={view} X={X} Y={Y} compact={!!p.compact} target={L.guide.hitId != null ? byId.get(L.guide.hitId) : undefined} /> : null}
      </svg>

      {/* what moves (workers, trails, coins, the move arrow) and what sits over it (pins, the launcher), in an svg of its
          own over the map: a frame of a harvest replay repaints only this, not every building under it */}
      <svg viewBox={`0 0 ${vw} ${vh}`} class="map-top" aria-hidden="true">

        {(L.trails ?? []).length ? (
          <g class="trails" aria-hidden="true">
            {L.trails!.map((t, i) => <polyline key={i} points={t.pts.map(([x, y]) => `${X(x)},${Y(y)}`).join(' ')} stroke={t.c} />)}
          </g>
        ) : null}

        {L.arrow ? (() => {
          const [ax, ay] = L.arrow.from, [bx, by] = L.arrow.to;
          const mx = (X(ax) + X(bx)) / 2, my = (Y(ay) + Y(by)) / 2;
          const dx = X(bx) - X(ax), dy = Y(by) - Y(ay);
          const len = Math.hypot(dx, dy) || 1;
          const bend = Math.min(2.2, len * 0.25);
          const qx = mx - (dy / len) * bend, qy = my + (dx / len) * bend;
          return (
            <g class="move-arrow" aria-hidden="true">
              <path d={`M${X(ax)} ${Y(ay)}Q${qx} ${qy} ${X(bx)} ${Y(by)}`} marker-end={`url(#${uid}arrowhead)`} />
              <circle cx={X(ax)} cy={Y(ay)} r="0.13" />
            </g>
          );
        })() : null}

        {(L.balls ?? []).map((b, i) => <circle key={i} cx={X(b.x)} cy={Y(b.y)} r={b.r ?? ballR} fill={b.c} class="ball" />)}

        {(L.pops ?? []).map((q, i) => (
          <text key={i} x={X(q.x)} y={Y(q.y) - q.age * 0.9} class="pop" style={{ opacity: Math.max(0, 1 - q.age), fill: q.c }}>{q.text}</text>
        ))}

        {/* the biggest gains: a numbered pin on each building, the words in the key under the map (PinKey) */}
        {pins.length ? (
          <g class="gain-pins" aria-hidden="true">
            {/* a pin crowded off its own building points back at it: a thin line to a dot on the building's centre */}
            {pins.map((q) => (q.leader ? (
              <g key={`l${q.n}`} class={`pin-leader tone-${q.tone}`}>
                <line x1={X(q.x)} y1={Y(q.y)} x2={X(q.leader.x)} y2={Y(q.leader.y)} style={{ strokeWidth: `${pinR * 0.14}px` }} />
                <circle cx={X(q.leader.x)} cy={Y(q.leader.y)} r={pinR * 0.28} style={{ strokeWidth: `${pinR * 0.08}px` }} />
              </g>
            ) : null))}
            {pins.map((q) => (
              <g key={q.n} class={`gain-pin tone-${q.tone}`} transform={`translate(${X(q.x)} ${Y(q.y)})`}>
                <circle r={pinR} />
                <text y={pinR * 0.4} style={{ fontSize: `${pinR * 1.25}px` }}>{q.n}</text>
              </g>
            ))}
          </g>
        ) : null}

        {!L.guide && (L.launchX != null || map.launch) ? (() => {
          const lx = L.launchX ?? map.launch.x;
          const ray = rel?.rays.find((r) => !r.alt);
          const launchDeg = L.aim ? L.aim.angleDeg : ray ? Math.atan2(ray.to[1] - ray.from[1], ray.to[0] - ray.from[0]) * 180 / Math.PI : null;
          const y = Y(view.y0) + (p.compact ? 0.15 : 0.62);
          return (
            <g class="launcher" aria-hidden="true">
              <path d={`M${X(lx)} ${y - 0.12}l0.28 0.42h-0.56z`} />
              {!p.compact ? <text x={X(lx)} y={y + 0.62}>{launchDeg != null ? `launch, aim ${launchDeg.toFixed(1)}°` : 'launch'}</text> : null}
            </g>
          );
        })() : null}
      </svg>

      {hoverB && !drag && p.onSelect ? (
        <HoverCard px={hover!.px} py={hover!.py}>
          <BuildingCard b={hoverB} inRange={inRangeOf(hoverB.id)} />
        </HoverCard>
      ) : null}
      {notice ? <p class="map-notice" role="status">{notice}</p> : null}
    </div>
  );
}

/** A building's card: a small icon beside its name and level, then its short facts. The hover card and the Town
 *  sheet's Selected panel both show it. */
export function BuildingCard({ b, inRange }: { b: BuildingView; inRange: string | null }) {
  const kind = b.planned ? 'planned building' : b.state === 'kScaffold' ? 'under construction' : b.state === 'kUpgrading' ? 'upgrading' : ROLE_LABEL[b.role];
  return (
    <div class="card-body">
      <div class="card-head">
        <span class="card-icon"><BuildingIcon type={b.type} size={32} /></span>
        <div class="card-id">
          <p class="card-title">{b.name}</p>
          <p class="card-meta">Level {b.lvl + 1} {kind} · at {b.x},{b.y}{b.rot ? `, turned ${b.rot * 90}°` : ''}</p>
        </div>
      </div>
      {b.card.length ? <ul class="card-facts">{b.card.map((t, i) => <li key={i}>{t}</li>)}</ul> : null}
      {inRange ? <p class="card-range"><b>In range now:</b> {inRange}</p> : null}
    </div>
  );
}

/** The words for the numbered pins on the proposal map: one line per pin, readable at any width. */
export function PinKey({ callouts, buildings }: { callouts: Callout[]; buildings: BuildingView[] }) {
  const pins: Pin[] = placePins(callouts, buildings);
  if (!pins.length) return null;
  return (
    <div class="pin-key">
      <p class="pin-key-title">Biggest gains</p>
      <ol>
        {pins.map((q) => (
          <li key={q.id} class={`tone-${q.tone}`}>
            <span class="pin-n" aria-hidden="true">{q.n}</span>
            <span><b>{q.text}</b>{q.where ? <span class="pin-where"> · {q.where}</span> : null}</span>
          </li>
        ))}
      </ol>
    </div>
  );
}

export const roleLabel = ROLE_LABEL;

const WEDGE_MAX = 15;

/** The dial at the launch spot: the angle from 0° (right) round to the aim, the game's 20-160° limits, and the aim in
 *  degrees. */
function GuideDial({ sx, sy, deg }: { sx: number; sy: number; deg: number }) {
  const R = 2.1;
  const at = (d: number, r: number): [number, number] => [sx + Math.cos((d * Math.PI) / 180) * r, sy - Math.sin((d * Math.PI) / 180) * r];
  const pt = (d: number, r: number) => `${at(d, r)[0]} ${at(d, r)[1]}`;
  const mid = at(deg < 90 ? deg + 13 : deg - 13, R + 0.55);
  const label = `${deg.toFixed(1)}°`, w = label.length * 0.24 + 0.3;
  return (
    <g class="guide-dial">
      <path class="gd-fan" d={`M${sx} ${sy}L${pt(0, R)}A${R} ${R} 0 0 0 ${pt(deg, R)}Z`} />
      <path class="gd-arc" d={`M${pt(AIM_MIN_DEG, R)}A${R} ${R} 0 0 0 ${pt(AIM_MAX_DEG, R)}`} />
      {[AIM_MIN_DEG, 90, AIM_MAX_DEG].map((d) => <line key={d} class="gd-tick" x1={at(d, R - 0.12)[0]} y1={at(d, R - 0.12)[1]} x2={at(d, R + 0.12)[0]} y2={at(d, R + 0.12)[1]} />)}
      <g class="guide-tag is-angle"><rect x={mid[0] - w / 2} y={mid[1] - 0.34} width={w} height="0.62" rx="0.08" /><text x={mid[0]} y={mid[1] + 0.12}>{label}</text></g>
    </g>
  );
}

/** The aiming guide on the map: where to stand, the aim line, where to put the cursor (as far along the aim as the
 *  map shows, so a hand error moves the line least), where the preview line first touches, and the faint wedge of
 *  aims that still first touch the same face. */
function GuideLayer({ g, view, X, Y, compact, target }: {
  g: AimGuide; view: { x0: number; x1: number; y0: number; y1: number }; X: (x: number) => number; Y: (y: number) => number;
  compact: boolean; target?: BuildingView;
}) {
  const [sx, sy] = g.stand;
  const box = { x0: view.x0, x1: view.x1, y0: Math.max(view.y0, sy), y1: view.y1 };
  const cur = farPoint(g.stand, g.angleDeg, box);
  const len = Math.hypot(cur[0] - sx, cur[1] - sy);
  const ray = (d: number) => { const a = ((g.angleDeg + d) * Math.PI) / 180; return [sx + Math.cos(a) * len, sy + Math.sin(a) * len] as const; };
  const w = g.window ? [Math.max(-WEDGE_MAX, g.window[0]), Math.min(WEDGE_MAX, g.window[1])] : null;
  const hit = g.hit;
  const lbl = (x: number, y: number, text: string, cls: string, dy = -0.42) => {
    const tw = text.length * 0.19 + 0.4;
    const bx = Math.min(Math.max(X(x) - tw / 2, X(view.x0) + 0.05), X(view.x1) - tw - 0.05);
    return (
      <g class={`guide-tag ${cls}`}>
        <rect x={bx} y={Y(y) + dy - 0.4} width={tw} height="0.52" rx="0.08" />
        <text x={bx + tw / 2} y={Y(y) + dy - 0.05}>{text}</text>
      </g>
    );
  };
  return (
    <g class="guide" aria-hidden="true">
      {w ? (() => {
        const a = ray(w[0]), b = ray(w[1]);
        return <path class="guide-wedge" d={`M${X(sx)} ${Y(sy)}L${X(a[0])} ${Y(a[1])}L${X(b[0])} ${Y(b[1])}Z`} />;
      })() : null}
      {!compact ? <GuideDial sx={X(sx)} sy={Y(sy)} deg={g.angleDeg} /> : null}
      {target ? <path class="guide-target-bld" d={outline(target.cells, X, Y)} /> : null}
      <line class="guide-line" x1={X(sx)} y1={Y(sy)} x2={X(cur[0])} y2={Y(cur[1])} />
      {hit ? <line class="guide-line is-lit" x1={X(sx)} y1={Y(sy)} x2={X(hit[0])} y2={Y(hit[1])} /> : null}
      {hit ? <circle class="guide-hit" cx={X(hit[0])} cy={Y(hit[1])} r="0.2" /> : null}
      <g class="guide-cursor" transform={`translate(${X(cur[0])} ${Y(cur[1])})`}>
        <circle r="0.42" /><circle r="0.12" class="dot" />
        <path d="M-0.7 0h0.4M0.3 0h0.4M0 -0.7v0.4M0 0.3v0.4" />
      </g>
      <g class="guide-stand" transform={`translate(${X(sx)} ${Y(sy)})`}>
        <path d="M0 -0.05l0.32 0.5h-0.64z" /><circle cy="-0.32" r="0.17" />
      </g>
      {!compact ? lbl(cur[0], cur[1], 'cursor here', 'is-cursor', cur[1] > view.y1 - 1.5 ? 1.3 : -0.55) : null}
      {!compact ? (() => {
        // under the x axis, beside the figure on the side away from the aim: off the buildings and the tile numbers
        const text = `stand at x ${sx.toFixed(2)}, aim ${g.angleDeg.toFixed(1)}°`, tw = text.length * 0.19 + 0.4;
        const right = Math.cos((g.angleDeg * Math.PI) / 180) < 0;
        const bx = right ? X(sx) + 0.45 : X(sx) - 0.45 - tw;
        const ty = Math.max(Y(sy) - 0.26, Y(view.y0) + 0.66);
        return (
          <g class="guide-tag is-stand">
            <rect x={bx} y={ty} width={tw} height="0.52" rx="0.08" />
            <text x={bx + tw / 2} y={ty + 0.35}>{text}</text>
          </g>
        );
      })() : null}
    </g>
  );
}

/** The card under the pointer, placed against the viewport (clientX/clientY): 14 px to the lower right of the pointer,
 * flipped to the other side where it would run off the screen, and kept inside it. It is rendered into <body>, so no
 * ancestor with a transform or filter (the sheet's rise-in, the CRT look) becomes its containing block and moves it. */
export const HOVER_GAP = 14;
export function hoverCardPos(px: number, py: number, w: number, h: number, vw: number, vh: number): { left: number; top: number } {
  const place = (p: number, size: number, room: number) => {
    let v = p + HOVER_GAP;
    if (v + size > room - 4) v = p - HOVER_GAP - size;
    return Math.max(4, Math.min(v, room - 4 - size));
  };
  return { left: place(px, w, vw), top: place(py, h, vh) };
}

export function HoverCard(p: { px: number; py: number; children: ComponentChildren }) {
  const ref = useRef<HTMLDivElement>(null);
  const [pos, setPos] = useState<{ left: number; top: number } | null>(null);
  useLayoutEffect(() => {
    const el = ref.current;
    if (!el) return;
    setPos(hoverCardPos(p.px, p.py, el.offsetWidth, el.offsetHeight, document.documentElement.clientWidth, window.innerHeight));
  }, [p.px, p.py, p.children]);
  if (typeof document === 'undefined') return null;
  return createPortal(
    <div ref={ref} class="hovercard" role="tooltip"
      style={pos ? { left: `${pos.left}px`, top: `${pos.top}px` } : { left: `${p.px + HOVER_GAP}px`, top: `${p.py + HOVER_GAP}px`, visibility: 'hidden' }}>
      {p.children}
    </div>,
    document.body,
  );
}
