import { useEffect, useMemo, useState } from 'preact/hooks';
import type { AimMode, AimViewResult, BuildingView, MapInfo } from '../engine';
import { num1, score } from '../lib/format';
import { aimLine, replayFrame, type Replay } from '../lib/replay';
import { farPoint, viewBox, WORKER_COLOURS, type AimGuide } from '../lib/scene';
import { aimMode, reducedMotion, selected } from '../state';
import { Glyph, ResIcon, UIIcon } from './Icon';
import type { Overlays } from './MapView';
import { useClock } from './Plan';
import { Scene } from './Stage';

export interface ReplaySide { key: string; label: string; rep: Replay; buildings: BuildingView[] }

const RES_ORDER: [string, string][] = [['kWheat', 'wheat'], ['kWood', 'wood'], ['kStone', 'stone'], ['kGold', 'gold'], ['bp', 'build points']];
const SPEEDS = [0.5, 1, 2];

/** One or two harvests on a shared clock: workers launch, bounce, speed up, empty tiles (which then let them
 *  through), fill scaffolds and mine gold, with running totals under each. */
export function HarvestReplayView({ map, sides, overlays }: { map: MapInfo; sides: ReplaySide[]; overlays: Overlays }) {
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
                    <div key={k} class={f.got[k] ? 'is-live' : ''}>
                      <dt><ResIcon res={k} size={16} /> <span class="visually-hidden">{label}</span></dt>
                      <dd><b>{num1(f.got[k] ?? 0)}</b><span class="of"> / {num1(total)}</span></dd>
                    </div>
                  );
                })}
                <div><dt>Bounces</dt><dd><b>{f.bounces}</b></dd></div>
                <div><dt>Out</dt><dd><b>{f.out}</b><span class="of"> / {s.rep.workers.length}</span></dd></div>
                <div><dt>Speed</dt><dd><b>{f.speed ? (f.speed / 1.125).toFixed(1) : '–'}</b><span class="of"> tiles/s</span></dd></div>
              </dl>
            </figure>
          );
        })}
      </div>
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

/** Both aim scores, the aiming instruction in buildings, and how the value falls off when the aim is off. */
export function AimPanel({ aim, compare }: { aim: AimViewResult | null | undefined; compare?: AimViewResult | null }) {
  const mode = aimMode.value;
  if (!aim) return <p class="muted">Simulating harvests…</p>;
  const a = aim.aim;
  return (
    <div class="aim-panel">
      <AimSwitch />
      <div class="aim-scores">
        {(['human', 'scripted'] as AimMode[]).map((m) => (
          <div key={m} class={`aim-score${m === mode ? ' is-on' : ''}`}>
            <span class="stat-label">{MODE_TEXT[m][0]} <span class="muted">({MODE_TEXT[m][1]})</span></span>
            <b>{score(aim.scores[m])}</b>
            <span class="muted">gold eq. an hour{compare ? `, was ${score(compare.scores[m])}` : ''}</span>
          </div>
        ))}
      </div>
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
      <p class="hint">The town's value an hour when a person aims by eye, and when the helper aims exactly. The dotted line on the map is the aim preview for this launch; the fan is the range that still first touches the same face.</p>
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
export function SensitivityChart({ offset, spread }: { offset: [number, number][]; spread: [number, number][] }) {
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
        Off target: value of one harvest. Aiming by eye, spread ±{spread.map(([w]) => w).join('/')}°: {spread.map(([, v]) => score(v)).join(', ')}.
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
  const slip = (d: number) => (Math.atan(1 / d) * 180) / Math.PI;
  return (
    <div class="guide-card">
      <ol class="guide-steps">
        <li><span class="gs-mark is-stand" aria-hidden="true" /><div><b>Stand at x {g.stand[0].toFixed(2)}</b> on the bottom edge: {g.standText}.</div></li>
        <li><span class="gs-mark is-cursor" aria-hidden="true" /><div><b>Put the cursor on the white cross</b>, as far up the aim as the screen goes ({g.angleDeg.toFixed(1)}°).
          {' '}The game aims from you toward the cursor: there, a slip of one tile turns the aim {slip(far).toFixed(1)}°; one tile away it would be 45°.</div></li>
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
