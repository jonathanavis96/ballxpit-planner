import { useEffect, useMemo, useState } from 'preact/hooks';
import type { AimMode, AimViewResult, BuildingView, Evaluation, Layout, MapInfo, PlannedBuilding, ScoreOpts, Town } from '../engine';
import { num1, score, signedScore, townOf } from '../lib/format';
import { aimLine, evaluateOnce, replayFrame, type Replay } from '../lib/replay';
import { farPoint, viewBox, WORKER_COLOURS, type AimGuide } from '../lib/scene';
import { aimMode, reducedMotion, selected } from '../state';
import { Glyph, ResIcon, UIIcon } from './Icon';
import type { Overlays } from './MapView';
import { aimLean, mapX, outOfReach } from '../lib/aimReach';
import { AimDial } from './AimDial';
import { useClock } from './Plan';
import { Scene } from './Stage';

export interface ReplaySide { key: string; label: string; rep: Replay; buildings: BuildingView[] }

/** The side a replay calls new: what the search found, or what the player moved by hand (and both, once they moved
 *  something in a layout the search found). */
export const NOW_LABEL = 'Now (your save)';
export const newLabel = (from: 'search' | 'search-edited' | 'edits') => (from === 'search' ? 'New layout (found by the search)'
  : from === 'search-edited' ? 'New layout (search, with your edits)' : 'Your edits');

const RATES: [string, string, string][] = [['wheat_h', 'kWheat', 'Wheat'], ['wood_h', 'kWood', 'Wood'], ['stone_h', 'kStone', 'Stone'], ['gold_h', 'kGold', 'Gold']];

/** Above the two replays: what the town makes an hour now and with the new layout, and each resource's change. */
export function ReplayGain({ ev, own }: { ev: Evaluation;
  /** what the save makes at its own launch (the aim panel's "was"), when known */
  own?: number | null }) {
  const was = townOf(ev.save), now = townOf(ev.score), d = now - was;
  const a = new Map(ev.score.metrics.map((m) => [m.key, Number(m.value)])), b = new Map(ev.save.metrics.map((m) => [m.key, Number(m.value)]));
  return (
    <div class="replay-gain" role="group" aria-label="What the new layout gains">
      <p class="rg-main"><span class="stat-label">{ev.econ ? 'Town value an hour' : 'Layout score'}</span>
        <span class="was">{score(was)}</span> <UIIcon name="next" size={14} /> <b>{score(now)}</b> <span class={d >= 0 ? 'up' : 'down'}>{signedScore(d)}{ev.econ ? ' gold eq.' : ''}</span></p>
      {own != null && Math.abs(own - was) >= 0.5 ? <p class="muted">Both at the new layout's launch. At your save's own launch, your town makes {score(own)} now.</p> : null}
      <ul>
        {RATES.filter(([k]) => a.has(k)).map(([k, res, label]) => {
          const x = b.get(k) ?? 0, y = a.get(k)!, dd = y - x;
          return <li key={k}><ResIcon res={res} size={16} /> {label} <span class="was">{num1(x)}</span> <UIIcon name="next" size={10} /> <b>{num1(y)}</b> an hour
            <span class={dd > 0.05 ? 'up' : dd < -0.05 ? 'down' : 'muted'}> {Math.abs(dd) < 0.05 ? 'same' : `${dd > 0 ? '+' : '−'}${num1(Math.abs(dd))}`}</span></li>;
        })}
      </ul>
    </div>
  );
}

/** What the figures under each replay count: so far / by the end of this one harvest. */
function CounterKey() {
  return <p class="counter-key">Under each map, for this one harvest: <b>so far</b> / total by the end. Bounces: hits on buildings. Out: workers still flying / workers sent.</p>;
}

const RES_ORDER: [string, string][] = [['kWheat', 'wheat'], ['kWood', 'wood'], ['kStone', 'stone'], ['kGold', 'gold'], ['bp', 'build points']];
const SPEEDS = [0.5, 1, 2];

/** One or two harvests on a shared clock: workers launch, bounce, speed up, empty tiles (which then let them
 *  through), fill scaffolds and mine gold, with running totals under each. */
export function HarvestReplayView({ map, sides, overlays, gain, own }: { map: MapInfo; sides: ReplaySide[]; overlays: Overlays; gain?: Evaluation | null; own?: number | null }) {
  const dur = Math.max(...sides.map((s) => s.rep.duration), 0.1);
  const [speed, setSpeed] = useState(1);
  const clock = useClock(dur, speed);
  const [shown, setShown] = useState(sides.length - 1);
  useEffect(() => { if (!reducedMotion.value) clock.play(); }, [sides.map((s) => s.key).join('|')]);
  useEffect(() => { if (shown >= sides.length) setShown(sides.length - 1); }, [sides.length]);
  const frames = useMemo(() => sides.map((s) => replayFrame(s.rep, clock.t, s.buildings)), [sides, clock.t]);
  const ov = { ...overlays, reach: false, aura: false, covered: false, launch: false };
  const narrow = typeof matchMedia !== 'undefined' && matchMedia('(max-width: 900px)').matches;

  return (
    <div class={`replay sides-${sides.length}`}>
      {gain ? <ReplayGain ev={gain} own={own} /> : null}
      {sides.length > 1 ? (
        <div class="seg replay-pick" role="radiogroup" aria-label="Which harvest to show (narrow screens)">
          {sides.map((s, i) => (
            <button key={s.key} type="button" role="radio" aria-checked={shown === i} class={shown === i ? 'is-on' : ''} onClick={() => setShown(i)}>{s.label}</button>
          ))}
        </div>
      ) : null}
      <div class="replay-grid">
        {sides.map((s, i) => {
          const f = frames[i];
          return (
            <figure key={s.key} class={`replay-side${i === shown ? ' is-shown' : ''}`}>
              <figcaption class="replay-head">
                <span class="replay-title">{s.label}</span>
                <span class="replay-clock" aria-label="Harvest time left"><b>{f.left.toFixed(1)}</b> s left</span>
              </figcaption>
              <Scene map={map} buildings={s.buildings} overlays={ov} layers={f.layers} compact={sides.length > 1} forceMap={sides.length > 1 && narrow}
                selected={selected.value} onSelect={(id) => { selected.value = id; }} label={`${s.label}: the harvest replayed`} />
              <dl class="counters">
                {RES_ORDER.map(([k, label]) => {
                  const total = k === 'kGold' ? s.rep.totals.gold : k === 'bp' ? s.rep.totals.bp : s.rep.totals.collected[k] ?? 0;
                  if (!total && !f.got[k]) return null;
                  return (
                    <div key={k} class={f.got[k] ? 'is-live' : ''} title={`${label}: ${num1(f.got[k] ?? 0)} gathered so far, ${num1(total)} by the end of this harvest`}>
                      <dt><ResIcon res={k} size={16} /> <span class="counter-name">{label}</span></dt>
                      <dd><b>{num1(f.got[k] ?? 0)}</b><span class="of"> / {num1(total)}</span></dd>
                    </div>
                  );
                })}
                <div title="Hits on buildings and walls so far"><dt>Bounces</dt><dd><b>{f.bounces}</b></dd></div>
                <div title="Workers still flying / workers sent"><dt>Out</dt><dd><b>{f.out}</b><span class="of"> / {s.rep.workers.length}</span></dd></div>
                <div title="The average worker's speed now"><dt>Speed</dt><dd><b>{f.speed ? (f.speed / 1.125).toFixed(1) : '–'}</b><span class="of"> tiles/s</span></dd></div>
              </dl>
            </figure>
          );
        })}
      </div>
      <CounterKey />
      <div class="transport">
        <div class="transport-buttons">
          <button type="button" class="icon-btn" onClick={() => { clock.set(0); clock.play(); }} aria-label="Replay from the start"><UIIcon name="first" /></button>
          <button type="button" class="icon-btn is-main" onClick={() => clock.toggle()} aria-label={clock.playing ? 'Pause' : 'Play the harvest'}><UIIcon name={clock.playing ? 'pause' : 'play'} /></button>
          <div class="seg seg-s" role="radiogroup" aria-label="Replay speed">
            {SPEEDS.map((v) => <button key={v} type="button" role="radio" aria-checked={speed === v} class={speed === v ? 'is-on' : ''} onClick={() => setSpeed(v)}>{v}×</button>)}
          </div>
        </div>
        <div class="scrub">
          <input type="range" min={0} max={dur} step={0.01} value={clock.t} aria-label="Harvest time" aria-valuetext={`${clock.t.toFixed(1)} of ${dur.toFixed(1)} seconds`}
            onInput={(e) => clock.set(Number((e.currentTarget as HTMLInputElement).value))} />
        </div>
        <p class="transport-caption">
          <span class="step-no">{clock.t.toFixed(1)} s</span>
          {' '}One exact launch, with what each tile holds in your save{sides[0].rep.stockFrom === 'model' ? ' (modelled stock)' : ''}. Workers in launch order:{' '}
          {sides[sides.length - 1].rep.workers.map((w, i) => (
            <span key={w.char} class="worker-chip"><i style={{ background: WORKER_COLOURS[i % WORKER_COLOURS.length] }} />{w.name}</span>
          ))}
        </p>
      </div>
    </div>
  );
}

// ---------------------------------------------------------------- aim

const MODE_TEXT: Record<AimMode, [string, string, string]> = {
  human: ['By hand', '±6° and half a tile', 'hand'],
  scripted: ['Helper aims', 'exact, ±0.5°', 'target'],
};

export function AimSwitch() {
  return (
    <div class="seg aim-switch" role="radiogroup" aria-label="Who aims the harvest">
      {(['human', 'scripted'] as AimMode[]).map((m) => (
        <button key={m} type="button" role="radio" aria-checked={aimMode.value === m} class={aimMode.value === m ? 'is-on' : ''} onClick={() => { aimMode.value = m; }}>
          <UIIcon name={MODE_TEXT[m][2]} /> {MODE_TEXT[m][0]}
        </button>
      ))}
    </div>
  );
}

/** What the helper changes: it aims exactly, so it uses its own best launch near the one tuned for aiming by hand. */
export function helperChange(aim: AimViewResult): string {
  const h = aim.helper;
  if (!h) return 'The helper sets the launch exactly, every harvest.';
  const dx = h.launchInfo.x_tile - aim.launchInfo.x_tile;
  const dd = h.launchInfo.angle_deg - aim.launchInfo.angle_deg;
  const moves = Math.abs(dx) >= 0.005, turns = Math.abs(dd) >= 0.05;
  if (!moves && !turns) return 'The helper uses the same spot and angle, but hits them exactly every harvest.';
  const parts = [moves ? `stands at x ${mapX(h.launchInfo.x_tile).toFixed(2)} (by hand ${mapX(aim.launchInfo.x_tile).toFixed(2)})` : null,
    turns ? `aims ${h.launchInfo.angle_deg.toFixed(1)}° (by hand ${aim.launchInfo.angle_deg.toFixed(1)}°)` : null].filter(Boolean);
  return `The helper ${parts.join(' and ')}, exactly, every harvest: a shot too fine to rely on by eye.`;
}

/** What a layout makes in both aims, in gold equivalents an hour with no layout-rule penalties or move costs (the aim
 *  view's own scores are the search's totals, which take those off and can go below zero): by hand at `o.launch`, the
 *  helper at its own best launch (aim.helper), as the aim view scores them. */
export function townByAimOf(aim: AimViewResult, lay: Layout, pl: PlannedBuilding[], o: ScoreOpts, town: Town | null): Promise<Record<AimMode, number>> {
  return Promise.all([
    evaluateOnce(lay, pl, { ...o, aim: 'human' }, town),
    evaluateOnce(lay, pl, { ...o, aim: 'scripted', launch: aim.helper?.launch ?? o.launch }, town),
  ]).then(([h, x]) => ({ human: townOf(h.score), scripted: townOf(x.score) }));
}

/** Both aims' value (the helper at its own best launch; `town`, `compareTown`: townByAimOf), the aiming instruction in
 *  buildings, and how one harvest's value falls off when the aim is off. */
export function AimPanel({ aim, compare, town, compareTown }: {
  aim: AimViewResult | null | undefined; compare?: AimViewResult | null;
  town?: Record<AimMode, number> | null; compareTown?: Record<AimMode, number> | null;
}) {
  const mode = aimMode.value;
  if (!aim) return <p class="muted">Simulating harvests…</p>;
  const a = aim.aim;
  const gain = town ? town.scripted - town.human : 0;
  const rows: [AimMode, string, number | null, number | null][] = [
    ['human', 'By hand', town?.human ?? null, compare && compareTown ? compareTown.human : null],
    ['scripted', 'With the helper aiming', town?.scripted ?? null, compare && compareTown ? compareTown.scripted : null],
  ];
  return (
    <div class="aim-panel">
      <AimSwitch />
      <div class="aim-scores">
        {rows.map(([m, label, v, was]) => (
          <div key={m} class={`aim-score${m === mode ? ' is-on' : ''}`}>
            <span class="stat-label">{label}</span>
            <b>{v == null ? '…' : score(v)}{v != null && m === 'scripted' && Math.abs(gain) >= 0.05 ? <span class={`aim-gain ${gain > 0 ? 'is-up' : 'is-down'}`}> ({signedScore(gain)})</span> : null}</b>
            <span class="muted">gold eq. an hour{was != null ? `, was ${score(was)}` : ''}</span>
          </div>
        ))}
      </div>
      <p class="hint aim-helper-note">{helperChange(aim)}</p>
      {a ? (
        <>
          <ol class="aim-steps">
            <li><b>Stand</b> {a.landmark.stand.replace(/ #\d+/g, '')}.</li>
            <li><b>Aim {a.landmark.angle_deg.toFixed(1)}°</b> so the preview line first touches {a.landmark.target.replace(/ #\d+/g, '')}.</li>
            <li><b>Room for error:</b> {fmtWindow(a.landmark.window_deg)}</li>
          </ol>
          <SensitivityChart offset={a.offset_value} spread={a.spread_value} />
        </>
      ) : null}
      <p class="hint">What the town makes, in gold equivalents an hour. By hand allows for your aim being a few degrees off.</p>
    </div>
  );
}

function fmtWindow(w: [number, number]): string {
  const lo = -w[0], hi = w[1];
  const f = (v: number) => (v >= 15 ? 'more than 15°' : `${v.toFixed(1)}°`);
  const parts = [lo >= 0.1 ? `${f(lo)} clockwise` : null, hi >= 0.1 ? `${f(hi)} anticlockwise` : null].filter(Boolean);
  if (!parts.length) return 'none: the line only just touches that face, so take the exact angle.';
  const edge = lo < 0.1 ? ' Any turn clockwise changes what it hits first.' : hi < 0.1 ? ' Any turn anticlockwise changes what it hits first.' : '';
  return `the aim can be off by ${parts.join(' or ')} and still first touch the same face.${edge}`;
}

/** Value of one harvest when the aim is off by a fixed angle: a small line chart, 0 marked. */
export function SensitivityChart({ offset }: { offset: [number, number][]; spread?: [number, number][] }) {
  const W = 300, H = 118, pl = 40, pr = 10, pt = 12, pb = 26;
  const vals = offset.map((o) => o[1]);
  const v0 = offset.find((o) => o[0] === 0)?.[1] ?? vals[Math.floor(vals.length / 2)];
  const lo = Math.min(...vals, v0 * 0.6), hi = Math.max(...vals, v0);
  const x = (d: number) => pl + ((d + 8) / 16) * (W - pl - pr);
  const y = (v: number) => pt + (1 - (v - lo) / Math.max(1e-9, hi - lo)) * (H - pt - pb);
  const pts = offset.map(([d, v]) => `${x(d)},${y(v)}`).join(' ');
  const worst = Math.min(...vals);
  return (
    <figure class="sens">
      <svg viewBox={`0 0 ${W} ${H}`} role="img" aria-label={`Value of one harvest with the aim off by up to 8 degrees: from ${score(worst)} to ${score(Math.max(...vals))}, ${score(v0)} on target.`}>
        <line x1={pl} x2={W - pr} y1={y(v0)} y2={y(v0)} class="sens-ref" />
        <line x1={x(0)} x2={x(0)} y1={pt} y2={H - pb} class="sens-zero" />
        <polyline points={pts} class="sens-line" />
        {offset.map(([d, v]) => <circle key={d} cx={x(d)} cy={y(v)} r={d === 0 ? 4 : 2.6} class={d === 0 ? 'sens-dot is-zero' : 'sens-dot'} />)}
        {[-8, -4, 0, 4, 8].map((d) => <text key={d} x={x(d)} y={H - 8} class="sens-tick">{d > 0 ? `+${d}` : d}°</text>)}
        <text x={pl - 6} y={y(hi) + 4} class="sens-tick is-y">{score(hi)}</text>
        <text x={pl - 6} y={y(lo) + 4} class="sens-tick is-y">{score(lo)}</text>
      </svg>
      <figcaption>
        One harvest's value when the aim is off by a few degrees (the dot is a perfect shot).
      </figcaption>
    </figure>
  );
}

export { aimLine };
export function ReplayLegend() {
  return (
    <ul class="legend">
      <li><Glyph name="ball" size={14} /> worker</li>
      <li><span class="sw sw-empty" /> tile emptied: workers fly through</li>
      <li><span class="sw sw-bar" /> scaffold filling</li>
      <li><span class="sw sw-aim" /> aim preview</li>
    </ul>
  );
}

/** The aiming guide in words, beside the picture: where to stand, where to put the cursor (as far up the aim as the
 *  screen allows: the game aims from you toward the cursor, so a far cursor turns the aim least for the same slip of
 *  the hand), what the preview line should touch first, and the room for error. */
export function AimGuideSteps({ g, map, onShow }: { g: AimGuide; map: MapInfo; onShow?: () => void }) {
  const v = viewBox(map, false);
  const cur = farPoint(g.stand, g.angleDeg, { ...v, y0: Math.max(v.y0, g.stand[1]) });
  const far = Math.hypot(cur[0] - g.stand[0], cur[1] - g.stand[1]);
  const cannot = outOfReach(g.xWorld, g.angleDeg);
  const slip = (d: number) => (Math.atan(1 / d) * 180) / Math.PI;
  return (
    <div class="guide-card">
      <AimDial deg={g.angleDeg} />
      {cannot ? <p class="warn" role="note">{cannot}</p> : null}
      <ol class="guide-steps">
        <li><span class="gs-mark is-stand" aria-hidden="true" /><div><b>Stand at x {g.stand[0].toFixed(2)}</b> on the bottom edge: {g.standText}. In the game, the left and right arrow keys move you.</div></li>
        <li><span class="gs-mark is-cursor" aria-hidden="true" /><div><b>Aim {g.angleDeg.toFixed(1)}°, {aimLean(g.angleDeg)}:</b> put the cursor on the white cross, as far up the aim as the screen goes.
          {' '}The game shows no number: 0° is straight right, 90° straight up, 180° straight left. It aims from you toward the cursor: there, a slip of one tile turns the aim {slip(far).toFixed(1)}°; one tile away it would be 45°.</div></li>
        <li><span class="gs-mark is-hit" aria-hidden="true" /><div><b>Check the preview line first touches {g.target}</b> (lit on the map).</div></li>
        <li><span class="gs-mark is-wedge" aria-hidden="true" /><div><b>Room for error</b> (the faint wedge): {g.window ? windowText(g.window) : 'not reported for this launch.'}</div></li>
      </ol>
      {onShow ? <button type="button" class="btn btn-s" onClick={onShow}><UIIcon name="target" /> Show the aim on the town</button> : null}
    </div>
  );
}

function windowText(w: [number, number]): string {
  return fmtWindow(w);
}

export function GuideLegend() {
  return (
    <ul class="legend">
      <li><span class="gs-mark is-stand" /> stand here</li>
      <li><span class="gs-mark is-cursor" /> cursor here</li>
      <li><span class="gs-mark is-hit" /> first touch</li>
      <li><span class="gs-mark is-wedge" /> still hits the same face</li>
    </ul>
  );
}
