import { useState } from 'preact/hooks';
import type { Evaluation, Metric } from '../engine';
import { num, score, signedScore, townOf } from '../lib/format';
import { econ, fpsOverride, playMode, scoring, screenFps, simFps } from '../state';

function fmt(v: unknown, digits = 2): string {
  if (typeof v === 'number') return Number.isInteger(v) ? num(v) : Math.abs(v) >= 100 ? v.toFixed(1) : v.toFixed(digits);
  if (typeof v === 'string') return v.replace(/#\d+$/, '');
  if (v == null) return '–';
  return String(v);
}

const RATE_LABEL: Record<string, string> = {
  wheat_h: 'Wheat', wood_h: 'Wood', stone_h: 'Stone', gold_h: 'Gold', xp_h: 'Bonus XP', bp_h: 'Build points',
};

export function ScoreBlock({ ev, drag, label }: { ev: Evaluation | null; drag?: Evaluation | null; label?: string }) {
  const now = drag ?? ev;
  // the headline is what the town makes; the layout rules' penalties (which steer the search) are listed under it
  const total = now ? townOf(now.score) : undefined;
  const save = ev ? townOf(ev.save) : undefined;
  const rules = now?.score.rules ?? [];
  const diff = total != null && save != null ? total - save : 0;
  const isEcon = !!ev?.econ;
  const rates = (now?.score.metrics ?? []).filter((m) => m.group === 'rate');
  const saveRates = new Map((ev?.save.metrics ?? []).map((m) => [m.key, m]));
  return (
    <section class="scoreblock-wrap" aria-live="polite">
      <div class="scoreblock">
        <div class="sb-cell sb-main">
          <span class="sb-label">{drag ? 'If you drop it here' : label ?? (isEcon ? 'Town value per hour' : 'Layout score')}</span>
          <span class="sb-value">{total != null ? score(total) : '…'}</span>
          {isEcon ? <span class="sb-unit">gold equivalents</span> : null}
        </div>
        <div class="sb-cell">
          <span class="sb-label">The save</span>
          <span class="sb-num">{save != null ? score(save) : '…'}</span>
        </div>
        <div class={`sb-cell ${diff > 0.05 ? 'is-up' : diff < -0.05 ? 'is-down' : ''}`}>
          <span class="sb-label">Change</span>
          <span class="sb-num">{Math.abs(diff) >= 0.05 ? signedScore(diff) : 'none'}</span>
        </div>
      </div>
      {rules.length ? (
        <div class="rules-broken" role="note">
          <span class="rules-head">Layout rules not met</span>
          <ul>{rules.map((r) => <li key={r.key}>{r.text}</li>)}</ul>
          <span class="rules-why">You can still use this layout. These cost it in the search's ranking, but are not taken off the value above. <a href="#/optimise">Search for a better layout</a>: it tries to fix them.</span>
        </div>
      ) : null}
      {rates.length ? (
        <dl class="rates" aria-label="Resources per hour of play">
          {rates.map((m) => {
            const was = saveRates.get(m.key)?.value as number | undefined;
            const v = m.value as number;
            const d = was != null ? v - was : 0;
            return (
              <div key={m.key} class={Math.abs(d) >= 0.05 ? (d > 0 ? 'is-up' : 'is-down') : ''}>
                <dt>{RATE_LABEL[m.key] ?? m.key}<span class="per"> / h</span></dt>
                <dd>{fmt(v, 1)}{Math.abs(d) >= 0.05 ? <span class="rate-d"> {d > 0 ? '+' : '−'}{fmt(Math.abs(d), 1)}</span> : null}</dd>
              </div>
            );
          })}
        </dl>
      ) : null}
    </section>
  );
}

const ruleSum = (r: { rules?: { points: number }[] }) => (r.rules ?? []).reduce((a, p) => a + p.points, 0);

function Rows({ rows, save, other, valueCol }: { rows: Metric[]; save: Map<string, Metric>; other: Map<string, Metric> | null; valueCol?: boolean }) {
  return (
    <>
      {rows.map((m) => {
        const row = other?.get(m.key) ?? m;
        const s = save.get(m.key);
        const changed = s && fmt(row.value) !== fmt(s.value);
        return (
          <tr key={m.key} class={changed ? 'is-changed' : ''}>
            <th scope="row">{m.label}{valueCol && m.unitValue != null ? <span class="muted"> (×{fmt(m.unitValue, 3)})</span> : null}</th>
            <td class="n">{fmt(s?.value)}</td>
            <td class="n">{fmt(row.value)}</td>
            <td class="n">{m.group === 'reference' ? '' : fmt(row.points)}</td>
          </tr>
        );
      })}
    </>
  );
}

/** The objective table: the same rows and values as `python3 tools/layout.py --report`. */
export function MetricTable({ ev, compare }: { ev: Evaluation | null; compare?: Evaluation | null }) {
  if (!ev) return <p class="muted">Scoring…</p>;
  const save = new Map(ev.save.metrics.map((m) => [m.key, m]));
  const other = compare ? new Map(compare.score.metrics.map((m) => [m.key, m])) : null;
  const by = (g: Metric['group']) => ev.score.metrics.filter((m) => m.group === g);
  const head = (
    <thead>
      <tr><th scope="col">{ev.econ ? 'Per hour of play' : 'Objective'}</th><th scope="col" class="n">Save</th><th scope="col" class="n">{compare ? 'Proposal' : 'Now'}</th><th scope="col" class="n">{ev.econ ? 'Gold eq.' : 'Points'}</th></tr>
    </thead>
  );
  return (
    <div class="table-wrap">
      {ev.econ ? (
        <>
          <table class="metrics">
            {head}
            <tbody>
              <tr class="group"><th colSpan={4}>Resources (the value per unit in brackets)</th></tr>
              <Rows rows={by('rate')} save={save} other={other} valueCol />
              <tr class="group"><th colSpan={4}>Where the value comes from</th></tr>
              <Rows rows={by('part')} save={save} other={other} />
              <tr class="group"><th colSpan={4}>Layout shape, inside the value above</th></tr>
              <Rows rows={by('structure')} save={save} other={other} />
            </tbody>
            <tfoot>
              <tr><th scope="row">Town value per hour</th><td class="n">{score(townOf(ev.save))}</td><td class="n">{score(townOf((compare ?? ev).score))}</td><td class="n" /></tr>
              {(compare ?? ev).score.rules?.length || ev.save.rules?.length ? (
                <tr><th scope="row">Layout rules not met (search penalty)</th>
                  <td class="n">{score(ruleSum(ev.save))}</td><td class="n">{score(ruleSum((compare ?? ev).score))}</td><td class="n" /></tr>
              ) : null}
              <tr><th scope="row">Search score (value, rule penalties and moves)</th><td class="n">{score(ev.save.total)}</td><td class="n">{score((compare ?? ev).score.total)}</td><td class="n" /></tr>
            </tfoot>
          </table>
          <table class="metrics info">
            <caption>Reported, not scored</caption>
            <tbody><Rows rows={by('reference')} save={save} other={other} /></tbody>
          </table>
        </>
      ) : (
        <table class="metrics">
          {head}
          <tbody><Rows rows={by('scored')} save={save} other={other} /></tbody>
          <tfoot>
            <tr><th scope="row">Total</th><td class="n">{score(ev.save.total)}</td><td class="n">{score((compare ?? ev).score.total)}</td><td class="n" /></tr>
          </tfoot>
        </table>
      )}
      <table class="metrics info">
        <caption>For reference</caption>
        <tbody>
          {ev.info.map((i) => (
            <tr key={i.key}><th scope="row">{i.label}</th><td class="n">{fmt(i.save)}</td><td class="n">{fmt(i.now)}</td><td class="n" /></tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

const VALUE_KEYS: [string, string][] = [
  ['kWheat', 'Wheat'], ['kWood', 'Wood'], ['kStone', 'Stone'], ['xp', 'XP point'], ['bp', 'Build point'], ['stat', 'Stat point'],
];

/** How the economy score counts: lookahead, harvests per hour, and what each unit is worth in gold. */
export function ScoringPanel() {
  const e = econ.value;
  const sc = scoring.value;
  const [open, setOpen] = useState(false);
  if (!e) return null;
  const set = (patch: Partial<typeof sc>) => { scoring.value = { ...sc, ...patch }; };
  const setValue = (k: string, v: string) => {
    const values = { ...sc.values };
    if (v === '' || isNaN(Number(v))) delete values[k]; else values[k] = Number(v);
    set({ values });
  };
  const derived = (k: string) => e.rows.find((r) => r.res === k);
  const saveRate = e.opts.harvests_per_hour;
  const rateWhy = e.opts.harvests_per_hour_from === 'lifetime' && saveRate != null
    ? `Worked out from your save: ${e.opts.harvests_in_save} harvests in ${(e.opts.play_hours ?? 0).toFixed(1)} hours of play.`
    : e.opts.harvests_per_hour_from === 'default' ? 'Your save has too few harvests to tell, so this starts at one harvest every two hours.' : '';
  return (
    <section class="tb-section scoring" aria-labelledby="sc-h">
      <h2 id="sc-h" class="tb-h">How the score counts</h2>
      <div class="row">
        <label class="field small">
          <span>Abilities not on yet</span>
          <select value={String(sc.lookaheadLevels)} onChange={(ev) => set({ lookaheadLevels: Number((ev.currentTarget as HTMLSelectElement).value) })}>
            <option value="0">Count only abilities that are on</option>
            <option value="1">Count those 1 level away, at half</option>
            <option value="2">Count those up to 2 levels away</option>
            <option value="3">Count those up to 3 levels away</option>
          </select>
        </label>
        <label class="field small">
          <span>Harvests per hour of play</span>
          <input type="number" min={0} step={0.1} value={sc.harvestsPerHour ?? Number((saveRate ?? 0.5).toFixed(2))}
            onInput={(ev) => { const v = (ev.currentTarget as HTMLInputElement).value; set({ harvestsPerHour: v === '' ? null : Number(v) }); }} />
        </label>
      </div>
      <FrameRate />
      <p class="hint"><b>Abilities not on yet:</b> a house's ability counts once its character is levelled enough to turn it on; counting the ones a level or two away (at half value) keeps a good spot free for them.</p>
      <p class="hint"><b>Harvests per hour:</b> how often you harvest, which sets how much one harvest is worth against income that ticks by the hour. {rateWhy}</p>
      {sc.harvestsPerHour != null && saveRate != null ? (
        <button type="button" class="btn btn-quiet" onClick={() => set({ harvestsPerHour: null })}>Use your save's rate ({saveRate.toFixed(2)})</button>
      ) : null}
      <button type="button" class="linkish" aria-expanded={open} onClick={() => setOpen(!open)}>{open ? 'Hide' : 'Show'} what each unit is worth</button>
      {open ? (
        <>
          <table class="metrics values">
            <thead><tr><th scope="col">One unit of</th><th scope="col" class="n">Worth (gold)</th><th scope="col">Why</th></tr></thead>
            <tbody>
              {VALUE_KEYS.map(([k, label]) => {
                const d = derived(k);
                return (
                  <tr key={k}>
                    <th scope="row">{label}</th>
                    <td class="n"><input type="number" step="any" min={0} class="inline-num" aria-label={`${label} value in gold`}
                      value={sc.values[k] ?? Number((e.values[k] ?? 0).toFixed(3))} onChange={(ev) => setValue(k, (ev.currentTarget as HTMLInputElement).value)} /></td>
                    <td class="muted">{d ? `${num(d.income_h)} per hour coming in; your next upgrades need ${num(d.need)}, you hold ${num(d.have)}` : 'a judgement default'}{sc.values[k] != null ? ' (your value)' : ''}</td>
                  </tr>
                );
              })}
            </tbody>
          </table>
          <p class="hint">Gold is worth 1. A resource is worth more the longer your income takes to earn it and the more of your next upgrades it is short for. Clear a box to go back to the worked-out value.</p>
          {Object.keys(sc.values).length ? <button type="button" class="btn btn-quiet" onClick={() => set({ values: {} })}>Use the worked-out values</button> : null}
        </>
      ) : null}
    </section>
  );
}

const FPS_FROM = {
  yours: 'the rate you set',
  helper: "your game's rate, as the helper measures it",
  screen: "your screen's rate",
} as const;

/** The game's frame rate the harvests are simulated at (state.simFps), and a way to change it: bounce paths depend on
 *  it, and it differs per PC (60, 120, 144, 165, 240 Hz screens, VSync, frame caps). */
export function FrameRate() {
  const f = simFps.value;
  const auto = playMode.value === 'auto';
  // the text being typed: kept as typed (not saved per keystroke) until Enter or leaving the field
  const [draft, setDraft] = useState<string | null>(null);
  const commit = () => {
    if (draft === null) return;
    const t = draft.trim();
    if (t === '') fpsOverride.value = null; // empty: back to the screen's (or the game's) rate
    else {
      const v = Number(t);
      if (Number.isFinite(v) && v >= 20 && v <= 1000) fpsOverride.value = v;
    }
    setDraft(null); // out of range: the field shows the current rate again
  };
  return (
    <div class="framerate">
      <p class="framerate-now" aria-live="polite">
        {f ? <>Simulating at <b>{f.fps} fps</b>, {FPS_FROM[f.from]}.</> : <>Measuring your screen's frame rate…</>}
        {f?.from === 'screen' && auto ? ' The helper has not reported the game\'s rate yet.' : null}
      </p>
      <label class="field small">
        <span>Game frame rate (fps)</span>
        <input type="number" min={20} max={1000} step={1} value={draft ?? f?.fps ?? ''} aria-describedby="fps-hint"
          onInput={(ev) => setDraft((ev.currentTarget as HTMLInputElement).value)}
          onKeyDown={(ev) => { if (ev.key === 'Enter') commit(); else if (ev.key === 'Escape') setDraft(null); }}
          onBlur={commit} />
      </label>
      {fpsOverride.value ? (
        <button type="button" class="btn btn-quiet" onClick={() => { fpsOverride.value = null; }}>
          {auto ? "Use the game's rate" : `Use your screen's rate${screenFps.value ? ` (${screenFps.value})` : ''}`}
        </button>
      ) : null}
      <p class="hint" id="fps-hint"><b>Frame rate:</b> the game moves the workers once per frame, so where they bounce depends
        on your PC's frame rate (your screen's refresh rate with VSync on, or your frame cap). Set it to what the game runs at
        if that differs from {auto ? 'what the helper reports' : 'your screen'}.</p>
    </div>
  );
}
