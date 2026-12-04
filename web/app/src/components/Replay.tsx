import type { ComponentChildren } from 'preact';
import { useEffect, useMemo, useState } from 'preact/hooks';
import type { AimMode, AimViewResult, BuildingView, Evaluation, Layout, MapInfo, PlannedBuilding, ScoreOpts, Town } from '../engine';
import { num1, score, signedScore, townOf } from '../lib/format';
import { aimLine, evaluateOnce, replayFrame, type Replay } from '../lib/replay';
import { TALLY_RATES, tallyShare } from '../lib/tally';
import { farPoint, viewBox, WORKER_COLOURS, type AimGuide } from '../lib/scene';
import { aimMode, launchWritten, chooseAim, reducedMotion, selected } from '../state';
import { Glyph, ResIcon, UIIcon } from './Icon';
import type { Overlays } from './MapView';
import { aimLean, outOfReach, pastWalk } from '../lib/aimReach';
import { AimDial } from './AimDial';
import { useClock } from './Plan';
import { Scene } from './Stage';

export interface ReplaySide { key: string; label: string; rep: Replay; buildings: BuildingView[] }

/** The side a replay calls new: what the search found, or what the player moved by hand (and both, once they moved
 *  something in a layout the search found). */
export const NOW_LABEL = 'Now (your save)';
export const newLabel = (from: 'search' | 'search-edited' | 'edits') => (from === 'search' ? 'New layout (found by the search)'
  : from === 'search-edited' ? 'New layout (search, with your edits)' : 'Your edits');

interface TallySide { rep: Replay; got: Record<string, number>; t: number }

/** Above the two replays: what the town makes an hour now and with the new layout, rolling up from 0 as each harvest
 *  plays and standing at the engine's own figures once it is over (`ev.save`: now, at the town's own launch, the Town
 *  sheet's figure; `ev.score`: the new layout). The first side's replay paces "now", the last side's "new". */
export function HarvestTally({ ev, before, after, settled, action }: {
  ev: Evaluation;
  /** shown at the end of the row once both harvests are over (the result's next view) */
  action?: ComponentChildren;
  before: TallySide;
  after: TallySide;
  /** show the whole figures (reduced motion, before anything plays) */
  settled?: boolean;
}) {
  const share = (s: TallySide, res?: string) => (settled ? 1 : tallyShare(s.rep, s.got, s.t, res));
  const was = townOf(ev.save), will = townOf(ev.score), d = will - was;
  const fn = share(before), fx = share(after);
  const done = fn >= 1 && fx >= 1;
  const a = new Map(ev.score.metrics.map((m) => [m.key, Number(m.value)])), b = new Map(ev.save.metrics.map((m) => [m.key, Number(m.value)]));
  const unit = ev.econ ? 'gold eq. an hour' : 'points';
  const rows = TALLY_RATES.filter(([k]) => a.has(k) && (Math.abs(a.get(k)!) >= 0.05 || Math.abs(b.get(k) ?? 0) >= 0.05));
  // the figure at a share: the engine's number itself once whole, so the end reads exactly as every other sheet
  const at = (v: number, f: number, fmt: (x: number) => string) => fmt(f >= 1 ? v : v * f);
  return (
    <div class={`tally${done ? ' is-done' : ''}`} role="group" aria-label="What the town makes an hour, now and with the new layout">
      <p class="visually-hidden">{`Now ${score(was)}, with the new layout ${score(will)} ${unit} (${signedScore(d)}).`}</p>
      <div class="tally-main" aria-hidden="true">
        <span class="tally-cap">{ev.econ ? 'Town value an hour' : 'Layout score'}</span>
        <div class="tally-side is-now">
          <span class="tally-tag">Now</span>
          <b class="tally-num">{at(was, fn, score)}</b>
          <i class="tally-bar" style={{ '--f': fn }} />
        </div>
        <UIIcon name="next" size={18} />
        <div class="tally-side is-new">
          <span class="tally-tag">New layout</span>
          <b class="tally-num">{at(will, fx, score)}</b>
          <i class="tally-bar" style={{ '--f': fx }} />
        </div>
        <span class={`tally-delta ${d >= 0 ? 'is-up' : 'is-down'}`}>{signedScore(d)}<small> {ev.econ ? 'gold eq.' : ''}</small></span>
      </div>
      {action && done ? <div class="tally-action">{action}</div> : null}
      {rows.length ? (
        <ul class="tally-res" aria-label="Each resource an hour, now and with the new layout">
          {rows.map(([k, res, label]) => {
            const x = b.get(k) ?? 0, y = a.get(k)!, dd = y - x;
            const fa = share(before, res), fb = share(after, res);
            return (
              <li key={k} title={`${label} an hour: ${num1(x)} now, ${num1(y)} with the new layout`}>
                <ResIcon res={res} size={16} /><span class="visually-hidden">{label}</span>
                <span class="was" aria-hidden="true">{at(x, fa, num1)}</span><UIIcon name="next" size={10} />
                <b aria-hidden="true">{at(y, fb, num1)}</b>
                <span class="visually-hidden">{`${num1(x)} now, ${num1(y)} new`}</span>
                {fa >= 1 && fb >= 1 ? <span class={dd > 0.05 ? 'up' : dd < -0.05 ? 'down' : 'muted'}>{Math.abs(dd) < 0.05 ? 'same' : `${dd > 0 ? '+' : '−'}${num1(Math.abs(dd))}`}</span> : null}
              </li>
            );
          })}
        </ul>
      ) : null}
    </div>
  );
}

/** What the figures under each replay count: so far / what the tiles hold at launch (wheat, wood, stone: every tile,
 *  reached or not, so stock no worker reaches shows as missed); gold and build points: so far / by the end. */
function CounterKey() {
  return <p class="counter-key"><b>so far</b> / what the tiles hold (gold, build points: by the end)</p>;
}

const RES_ORDER: [string, string][] = [['kWheat', 'wheat'], ['kWood', 'wood'], ['kStone', 'stone'], ['kGold', 'gold'], ['bp', 'build points']];
const SPEEDS = [0.5, 1, 2];

/** One or two harvests on a shared clock: workers launch, bounce, speed up, empty tiles (which then let them
 *  through), fill scaffolds and mine gold, with running totals under each. */
export function HarvestReplayView({ map, sides, overlays, gain, onNext }: {
  map: MapInfo; sides: ReplaySide[]; overlays: Overlays; gain?: Evaluation | null;
  /** what to look at once the harvest is over (the result's before / after): a button at the end of the replay */
  onNext?: { label: string; icon: string; go: () => void };
}) {
  const dur = Math.max(...sides.map((s) => s.rep.duration), 0.1);
  const [speed, setSpeed] = useState(1);
  const clock = useClock(dur, speed);
  const [shown, setShown] = useState(sides.length - 1);
  useEffect(() => { if (!reducedMotion.value) clock.play(); }, [sides.map((s) => s.key).join('|')]);
  useEffect(() => { if (shown >= sides.length) setShown(sides.length - 1); }, [sides.length]);
  const frames = useMemo(() => sides.map((s) => replayFrame(s.rep, clock.t, s.buildings)), [sides, clock.t]);
  const ov = { ...overlays, reach: false, aura: false, covered: false, launch: false };
  const narrow = typeof matchMedia !== 'undefined' && matchMedia('(max-width: 900px)').matches;
  const over = clock.t >= dur - 1e-6;
  const nextBtn = onNext ? (
    <button type="button" class="btn btn-primary replay-next" onClick={onNext.go}><UIIcon name={onNext.icon} /> {onNext.label} <UIIcon name="next" size={14} /></button>
  ) : null;

  return (
    <div class={`replay sides-${sides.length}`}>
      {gain ? (
        <HarvestTally ev={gain} settled={reducedMotion.value && !clock.playing && clock.t === 0}
          before={{ rep: sides[0].rep, got: frames[0].got, t: clock.t }}
          after={{ rep: sides[sides.length - 1].rep, got: frames[sides.length - 1].got, t: clock.t }} action={nextBtn} />
      ) : null}
      {sides.length > 1 ? (
        <div class="seg replay-pick" role="radiogroup" aria-label="Which harvest to show (narrow screens)">
          {sides.map((s, i) => (
            <button key={s.key} type="button" role="radio" aria-checked={shown === i} class={shown === i ? 'is-on' : ''} onClick={() => setShown(i)}>{s.label}</button>
          ))}
        </div>
      ) : null}
      <div class="replay-stage">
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
                    const end = k === 'kGold' ? s.rep.totals.gold : k === 'bp' ? s.rep.totals.bp : s.rep.totals.collected[k] ?? 0;
                    const avail = k === 'kGold' || k === 'bp' ? undefined : s.rep.available?.[k];
                    const total = avail ?? end;
                    if (!total && !f.got[k]) return null;
                    const why = avail == null
                      ? `${num1(end)} by the end of this harvest`
                      : `${num1(avail)} on the tiles at launch, reached or not; ${num1(end)} by the end of this harvest, ${num1(Math.max(0, avail - end))} left on them`;
                    return (
                      <div key={k} class={f.got[k] ? 'is-live' : ''} title={`${label}: ${num1(f.got[k] ?? 0)} gathered so far, ${why}`}>
                        <dt><ResIcon res={k} size={16} /> <span class="counter-name">{label}</span></dt>
                        <dd><b>{num1(f.got[k] ?? 0)}</b><span class="of"> / {num1(total)}</span></dd>
                      </div>
                    );
                  })}
                  <div title="How many times a worker has bounced off a building or a wall so far this harvest"><dt>Worker hits</dt><dd><b>{f.bounces}</b></dd></div>
                  <div title="Workers still flying / workers sent"><dt>Out</dt><dd><b>{f.out}</b><span class="of"> / {s.rep.workers.length}</span></dd></div>
                  <div title="The average worker's speed now"><dt>Speed</dt><dd><b>{f.speed ? (f.speed / 1.125).toFixed(1) : '–'}</b><span class="of"> tiles/s</span></dd></div>
                </dl>
              </figure>
            );
          })}
        </div>
        {nextBtn && over && !gain ? <div class="replay-over">{nextBtn}</div> : null}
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
          {sides[0].rep.stockFrom === 'model' ? ' (modelled stock)' : ''}{' '}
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
  scripted: ['Helper aims', 'the exact planned angle', 'target'],
};

export function AimSwitch() {
  return (
    <div class="seg aim-switch" role="radiogroup" aria-label="Who aims the harvest">
      {(['human', 'scripted'] as AimMode[]).map((m) => (
        <button key={m} type="button" role="radio" aria-checked={aimMode.value === m} class={aimMode.value === m ? 'is-on' : ''} onClick={() => chooseAim(m)}>
          <UIIcon name={MODE_TEXT[m][2]} /> {MODE_TEXT[m][0]}
        </button>
      ))}
    </div>
  );
}

/** What the helper changes: the same launch as by hand, hit exactly every harvest. */
export function helperChange(_aim: AimViewResult): string {
  // the helper launches from the layout's own spot and angle (the figures beside this are at that launch)
  return 'The helper uses the same spot and angle, but hits them exactly every harvest.';
}

/** What a layout makes in both aims, in gold equivalents an hour with no layout-rule penalties or move costs (the aim
 *  view's own scores are the search's totals, which take those off and can go below zero). Both at the layout's own
 *  launch (`o.launch`; none: the save's), what a harvest would actually do: one number per aim mode on every page, never
 *  a best-launch upper bound (the maintainer's decision, 4 Dec). `_aim` is kept for the callers' signature. */
export function townByAimOf(_aim: AimViewResult, lay: Layout, pl: PlannedBuilding[], o: ScoreOpts, town: Town | null): Promise<Record<AimMode, number>> {
  return Promise.all([
    evaluateOnce(lay, pl, { ...o, aim: 'human' }, town),
    evaluateOnce(lay, pl, { ...o, aim: 'scripted' }, town),
  ]).then(([h, x]) => ({ human: townOf(h.score), scripted: townOf(x.score) }));
}

/** Both aims' value at the layout's own launch (`town`, `compareTown`: townByAimOf), the aiming instruction in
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
  const written = launchWritten();
  const cannot = outOfReach(g.xWorld, g.angleDeg, written);
  const noWalk = written && pastWalk(g.xWorld);
  const slip = (d: number) => (Math.atan(1 / d) * 180) / Math.PI;
  return (
    <div class="guide-card">
      <AimDial deg={g.angleDeg} />
      {cannot ? <p class="warn" role="note">{cannot}</p> : null}
      <ol class="guide-steps">
        <li><span class="gs-mark is-stand" aria-hidden="true" /><div>{noWalk
          ? <><b>The new save puts you at the right spot</b> (x {g.stand[0].toFixed(2)} on the bottom edge: {g.standText}; Download new save, or the helper's harvest). Do not walk: one step and the game moves you back toward the lift.</>
          : <><b>Stand at x {g.stand[0].toFixed(2)}</b> on the bottom edge: {g.standText}. In the game, the left and right arrow keys move you.</>}</div></li>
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
