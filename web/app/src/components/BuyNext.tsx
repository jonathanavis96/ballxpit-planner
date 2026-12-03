// Buy next: new buildings, upgrades and land in one ranked list (tools/buy_next.py, run by engine-rs in WebAssembly in its own
// worker), the order of the next purchases, and per row the town before and after it.
import { useEffect, useMemo, useState } from 'preact/hooks';
import { engine } from '../engine';
import type { BuyDetail, BuyNextProgress, BuyNextView, BuyRow, BuyStep, Cell, Cost, MapInfo, Res } from '../engine';
import { RES, RES_NAME } from '../lib/appdata';
import { buyNextRequest, requestKey } from '../lib/buynext';
import { costText, duration, num, num1 } from '../lib/format';
import { aimMode, goldPerRun, map, reducedMotion, scoring, simFps, town } from '../state';
import { BuildingIcon, ResIcon } from './Icon';
import { AimSwitch } from './Replay';

export { cadence } from '../lib/buynext';

const KIND: Record<string, string> = { upgrade: 'Upgrade', build: 'Build', land: 'Land', bundle: 'Bundle', replace: 'Replace', level: 'Level' };

function signedH(v: number): string {
  return `${v >= 0 ? '+' : '−'}${num1(Math.abs(v))}`;
}

function affordText(r: BuyRow): string {
  if (r.afford_now) return 'Now';
  if (r.afford_harvests == null) return 'Not at this income';
  return `In ${r.afford_harvests} harvest${r.afford_harvests === 1 ? '' : 's'}`;
}

export function BuyNextPanel() {
  const t = town.value!;
  // the Upgrades sheet's "Gold per run" too: it sets the run gold in the income behind affordability and the order
  const req = buyNextRequest(t, { aim: aimMode.value, harvestsPerHour: scoring.value.harvestsPerHour, goldPerRun: goldPerRun.value, fps: simFps.value?.fps, frameJitter: simFps.value?.jitter,
    frameDouble: simFps.value?.double, frameTriple: simFps.value?.triple });
  const { harvestsPerHour: hph, harvestsPerHourSource: hphSource } = req;
  const key = requestKey(req);
  const [view, setView] = useState<BuyNextView | null>(null);
  // working from the first render, as the effect below sets it: starting at null drew the panel without its working
  // line for a frame, then pushed everything under it down 52 px (layout shift 0.5 on desktop)
  const [prog, setProg] = useState<BuyNextProgress | null>(() => ({ done: 0, what: 'the town as it is' }));
  const [err, setErr] = useState<string | null>(null);
  const [open, setOpen] = useState<string | null>(null);
  const [runKey, setRunKey] = useState(0);

  useEffect(() => {
    const ac = new AbortController();
    setView(null); setErr(null); setProg({ done: 0, what: 'the town as it is' });
    const t0 = performance.now();
    engine.buyNext(req, setProg, ac.signal)
      .then((v) => { setView(v); setProg(null); setOpen(v.out.rows[0]?.key ?? null); void t0; })
      .catch((e: Error) => { if (e.name !== 'AbortError') { setErr(e.message); setProg(null); } });
    return () => ac.abort();
  }, [t, key, runKey]);

  const out = view?.out;
  return (
    <section class="buy" aria-labelledby="buy-h" aria-busy={prog ? 'true' : 'false'}>
      <div class="rec-head">
        <h2 id="buy-h">Buy next</h2>
        <AimSwitch />
      </div>
      <p class="hint">
        New buildings, upgrades and land, each simulated on your town: placed at its best spot (moving small tiles aside
        when the town is full), the launch re-tuned, harvests checked for trapped workers. Ranked by how fast it pays for
        itself; houses that bring a new character come first. {num1(hph)} harvests an hour ({hphSource}); gold a run: {req.goldPerRun != null ? `${num(req.goldPerRun)} (your setting above)` : 'your average'}.
      </p>
      {prog && <Working p={prog} />}
      {err && <p class="error" role="alert">{err} <button type="button" class="btn btn-s" onClick={() => setRunKey((k) => k + 1)}>Try again</button></p>}
      {out && (
        <>
          {out.relayout?.used ? (
            <p class="buy-relayout" role="note">
              <b>Re-layout first: {signedH(out.relayout.gain_h)}/h</b> with no purchase, moving {out.relayout.moves!.length} building{out.relayout.moves!.length === 1 ? '' : 's'}
              {' '}(town now {num1(out.now.value)}/h, re-laid {num1(out.relayout.value!)}/h; Optimise finds it too). A worker stuck in a pocket:
              {' '}{out.relayout.trapped} of 12 simulated harvests after it, {out.now.trapped} now{out.relayout.trapped ? ' (a purchase that frees him gains that too)' : ''}.
              Every gain below is on top of it, on the re-laid town.
            </p>
          ) : out.relayout ? (
            <p class="hint">No re-layout used: {out.relayout.why}. Gains are on the town as it stands.</p>
          ) : null}
          {out.now.trapped > 0 && !out.relayout?.used && (
            <p class="buy-warn" role="note">
              As the town stands, a worker gets stuck in a pocket in {out.now.trapped} of 12 simulated harvests. A purchase that
              frees him gains that too.
            </p>
          )}
          <p class="buy-stock">
            <span>In store:</span>
            {RES.map((r) => <span key={r} class="chip"><ResIcon res={r} size={14} /> {num(out.stock[r] ?? 0)}</span>)}
            <span class="muted">· a harvest brings about</span>
            {RES.map((r) => <span key={r} class="chip chip-soft"><ResIcon res={r} size={14} /> {num((out.income_h[r] ?? 0) / out.harvests_per_hour)}</span>)}
            <span class="muted">(gold includes a run's)</span>
          </p>
          {out.plan && (() => {
            const pl = out.plan;
            // null hours: never (a resource the plan is short of with no income)
            const hrs = (r: Res) => pl.hours[r] ?? Infinity;
            const top = [...RES].sort((a, b) => (hrs(a) === hrs(b) ? 0 : hrs(b) > hrs(a) ? 1 : -1))[0];
            // never (no income for a resource it is short of): no line, as a duration it says nothing useful
            if (pl.plan_h == null || pl.plan_h_now == null) return null;
            return (
              <p class="hint buy-plan">
                Values by need: everything you own maxed and every blueprint you do not own built takes about {duration(pl.plan_h ?? Infinity)} of
                play{out.relayout?.used ? ` re-laid (${duration(pl.plan_h_now ?? Infinity)} as the town stands)` : ''}. {RES_NAME[top][0].toUpperCase()}{RES_NAME[top].slice(1)} holds
                it up most, so a unit of it is worth most; a resource you will have plenty of counts for little.
              </p>
            );
          })()}
          {out.rows.length ? (
            <ol class="buy-rank">
              {out.rows.map((r, i) => (
                <BuyItem key={r.key} r={r} i={i} open={open === r.key} onToggle={() => setOpen(open === r.key ? null : r.key)}
                  detail={view!.details[r.key]} mapInfo={map.value} baseCells={view!.baseCells} />
              ))}
            </ol>
          ) : <p class="muted">Nothing the model values gains from a purchase right now.</p>}
          {out.order.length > 0 && <Order steps={out.order} hph={out.harvests_per_hour} />}
          {out.unvalued.length > 0 && (
            <section class="buy-unvalued" aria-labelledby="buy-unv-h">
              <h3 id="buy-unv-h">Not valued by the economy model</h3>
              <p class="hint">Combat and stat buildings: what they do helps your runs, not the town's income, so the model cannot rank them. Their cost and what they do, cheapest affordable first.</p>
              <ul>
                {out.unvalued.map((r) => (
                  <li key={r.key}>
                    <span class="buy-label">{r.type && <BuildingIcon type={r.type} size={18} />}{r.label}</span>
                    <span class="buy-cost">{costText(r.cost as Cost)}</span>
                    <span class={`tag ${r.afford_now ? 'tag-afford' : 'tag-short'}`}>{affordText(r)}</span>
                    {r.text && r.text.length > 0 && <span class="buy-why">{r.text.join(' · ')}</span>}
                  </li>
                ))}
              </ul>
            </section>
          )}
          {out.dismantle.length > 0 && (
            <details class="buy-more">
              <summary>Only by dismantling something ({out.dismantle.length})</summary>
              <p class="hint">These fit only if a building with no positional effect (a trophy, an idol, a stat building) goes. Its own effect is not in the model, so the gain leaves it out: your call.</p>
              <ul>{[...out.dismantle].sort((a, b) => (b.gain_h ?? 0) - (a.gain_h ?? 0)).map((r) => <li key={r.key}>{r.label}: <b class="gain">{signedH(r.gain_h ?? 0)}/h</b> for {costText(r.cost as Cost)}</li>)}</ul>
            </details>
          )}
          {out.harvesters.length > 0 && (
            <details class="buy-more" open>
              <summary>Harvesters now: saturated or not</summary>
              <p class="hint">A Farm or Lumberyard takes from every tile in its range each cycle. Saturated means its tiles are already drawn as fast as they regrow: a higher level adds nothing there, faster regrowth, tile upgrades or more tiles in range do.</p>
              <ul>{out.harvesters.map((h) => <li key={h.id} class={h.saturated ? 'sat' : ''}>{h.text}</li>)}</ul>
            </details>
          )}
          {(out.levels?.length ?? 0) > 0 && (
            <details class="buy-more">
              <summary>House abilities at their next tier ({out.levels!.length})</summary>
              <p class="hint">Not bought: each tier comes with the resident's level. The gain is on today's layout, so you know whose levels pay.</p>
              <ul>{out.levels!.map((r) => <li key={r.key}><span>{r.label ?? r.name}</span>: <b class="gain">{signedH(r.gain_h ?? 0)}/h</b></li>)}</ul>
            </details>
          )}
          {out.unranked.length > 0 && (
            <details class="buy-more">
              <summary>Not ranked ({out.unranked.length})</summary>
              <ul>{out.unranked.map((r) => <li key={r.key}><span>{r.label ?? r.name}</span>: <span class="muted">{r.skip ?? (r.gain_h !== undefined ? `${signedH(r.gain_h)}/h in the model` : '')}</span></li>)}</ul>
            </details>
          )}
          <p class="hint">Values in gold equivalents per hour ({out.aim === 'scripted' ? 'helper aims' : 'aimed by hand'}): 1 wood = {num1(out.values.kWood)} gold, 1 stone = {num1(out.values.kStone)}, 1 wheat = {(out.values.kWheat ?? 0).toFixed(2)}. {out.market ? 'A Market is built, but its prices are not read yet, so costs use these values.' : 'No Market, so nothing can be bought for gold: costs use these values.'} Town now {num1(out.base.value)}/h.</p>
        </>
      )}
    </section>
  );
}

function Working({ p }: { p: BuyNextProgress }) {
  return (
    <div class="buy-working" role="status">
      <span class="buy-dig" aria-hidden="true"><i /><i /><i /></span>
      <span>Simulating harvests: {p.done} candidate{p.done === 1 ? '' : 's'} scored{p.what ? <span class="muted"> · {p.what}</span> : null}</span>
    </div>
  );
}

function BuyItem({ r, i, open, onToggle, detail, mapInfo, baseCells }: { r: BuyRow; i: number; open: boolean; onToggle: () => void; detail?: BuyDetail;
  mapInfo: MapInfo | null; baseCells: Record<number, Cell[]> | null }) {
  const id = `buy-d-${i}`;
  const icon = r.type ?? r.from_type ?? 'kLand';
  return (
    <li class={`buy-row kind-${r.kind}${open ? ' is-open' : ''}${r.unlock ? ' is-unlock' : ''}`} style={reducedMotion.value ? undefined : { animationDelay: `${Math.min(i, 12) * 40}ms` }}>
      <button type="button" class="buy-main" aria-expanded={open} aria-controls={id} onClick={onToggle}>
        <span class="rank-no">{i + 1}</span>
        <span class="buy-what">
          <span class="buy-label">{r.type || r.from_type ? <BuildingIcon type={icon} size={22} /> : <span class="land-glyph" aria-hidden="true" />}{r.label}</span>
          <span class="buy-why">{r.why}</span>
        </span>
        <span class={`tag tag-kind`}>{r.unlock ? 'Unlock first' : KIND[r.kind]}</span>
        <span class="buy-cost">{costText(r.cost as Cost)}</span>
        <span class="buy-gain"><b>{signedH(r.gain_h ?? 0)}</b><small>/h</small>
          {r.gain_now_h !== undefined && <small class="buy-today" title="On today's layout; the big number is after re-laying the town with it">today {signedH(r.gain_now_h)}</small>}</span>
        <span class="buy-pay">{r.payback_h == null ? 'never' : duration(r.payback_h)}<small> payback</small></span>
        <span class={`tag ${r.afford_now ? 'tag-afford' : 'tag-short'}`}>{affordText(r)}</span>
      </button>
      {open && detail && <div id={id} class="buy-detail"><Detail r={r} d={detail} mapInfo={mapInfo} baseCells={baseCells} /></div>}
    </li>
  );
}

const RATE_ROWS: [Res, string][] = RES.map((r) => [r, `${RES_NAME[r][0].toUpperCase()}${RES_NAME[r].slice(1)} per hour`]);

function Detail({ r, d, mapInfo, baseCells }: { r: BuyRow; d: BuyDetail; mapInfo: MapInfo | null; baseCells: Record<number, Cell[]> | null }) {
  const hb = d.before.harvest, ha = d.after.harvest;
  return (
    <div class="buy-ba">
      {mapInfo && <MiniMap m={mapInfo} d={d} baseCells={baseCells} />}
      <div class="buy-table">
        <table class="paths">
          <thead><tr><th scope="col">Simulated</th><th scope="col" class="n">Before</th><th scope="col" class="n">After</th><th scope="col" class="n">Change</th></tr></thead>
          <tbody>
            {RATE_ROWS.map(([k, label]) => {
              const a = d.before.rates[k] ?? 0, b = d.after.rates[k] ?? 0;
              return <tr key={k}><th scope="row"><ResIcon res={k} size={14} /> {label}</th><td class="n">{num1(a)}</td><td class="n">{num1(b)}</td><td class={`n ${b - a > 0.05 ? 'up' : b - a < -0.05 ? 'down' : ''}`}>{signedH(b - a)}</td></tr>;
            })}
            {hb && ha && <tr><th scope="row">Gold Mine gold a harvest</th><td class="n">{num1(hb.gold)}</td><td class="n">{num1(ha.gold)}</td><td class="n">{signedH(ha.gold - hb.gold)}</td></tr>}
            {hb && ha && <tr><th scope="row">Build points a harvest</th><td class="n">{num1(hb.bp)}</td><td class="n">{num1(ha.bp)}</td><td class="n">{signedH(ha.bp - hb.bp)}</td></tr>}
            <tr class="total"><th scope="row">Value, gold eq. per hour</th><td class="n">{num1(d.before.value)}</td><td class="n">{num1(d.after.value)}</td><td class="n up">{signedH(d.after.value - d.before.value)}</td></tr>
          </tbody>
        </table>
        <ul class="buy-facts">
          {r.staff && <li>Worked by <b>{r.staff}</b>{r.type === 'kGoldMine' ? `: stays home from the harvest (costs ${num1(r.staff_loss_h ?? 0)}/h, the least of the idle characters)` : ' (still harvests)'}</li>}
          {r.bounces != null && <li>{num(r.bounces)} worker bounces a harvest on it</li>}
          {r.kind === 'bundle' && r.parts && <li>Together: {r.parts.join('; ')}</li>}
          {r.moves && r.moves.length > 0 && <li>Makes room by moving {r.moves.map((m) => `${m.name} #${m.id} to (${m.to[0]},${m.to[1]})`).join(', ')}</li>}
          {r.build_points != null && <li>{num(r.build_points)} build points (bounces) before it works</li>}
          <li>Launch after: x {d.after.launch.x.toFixed(2)}, {(Math.atan2(d.after.launch.aim[1], d.after.launch.aim[0]) * 180 / Math.PI).toFixed(1)}°</li>
        </ul>
      </div>
    </div>
  );
}

const ROLE_FILL: Record<string, string> = {
  workstation: 'var(--r-work)', house: 'var(--r-house)', aura: 'var(--r-aura)', wall: 'var(--r-other)', scaffold: 'var(--r-other)',
};
const RES_FILL: Record<string, string> = { kWheatField: 'var(--r-wheat)', kForest: 'var(--r-forest)', kBoulder: 'var(--r-stone)', kRockyHill: 'var(--r-stone)', kCrystalMonolith: 'var(--r-gem)' };

/** The town from above (y up, as the map), with what the purchase changes: the new building, tiles it moves (ghost at
 *  the old place), the building it removes, the land it adds. */
function MiniMap({ m, d, baseCells }: { m: MapInfo; d: BuyDetail; baseCells: Record<number, Cell[]> | null }) {
  const geo = useMemo(() => {
    const cells: Cell[] = [...m.tiles];
    if (d.chunk) for (let y = d.chunk[1] * 6; y < d.chunk[1] * 6 + 6; y++) for (let x = d.chunk[0] * 8; x < d.chunk[0] * 8 + 8; x++) cells.push([x, y]);
    let x0 = Infinity, x1 = -Infinity, y0 = Infinity, y1 = -Infinity;
    for (const [x, y] of cells) { x0 = Math.min(x0, x); x1 = Math.max(x1, x); y0 = Math.min(y0, y); y1 = Math.max(y1, y); }
    return { x0, x1, y0, y1 };
  }, [m, d.chunk]);
  const S = 12;
  const W = (geo.x1 - geo.x0 + 1) * S, H = (geo.y1 - geo.y0 + 1) * S;
  const X = (x: number) => (x - geo.x0) * S;
  const Y = (y: number) => (geo.y1 - y) * S;
  const moved = new Set(d.moves.map((mv) => mv.id));
  const cellRects = (cs: Cell[], cls: string, fill?: string) => cs.map(([x, y]) => <rect key={`${cls}${x},${y}`} class={cls} x={X(x) + 0.5} y={Y(y) + 0.5} width={S - 1} height={S - 1} fill={fill} />);
  return (
    <svg class="buy-map" viewBox={`-2 -2 ${W + 4} ${H + 4}`} role="img" aria-label="The town before and after this purchase">
      {m.tiles.map(([x, y]) => <rect key={`t${x},${y}`} class="bm-tile" x={X(x)} y={Y(y)} width={S} height={S} />)}
      {d.chunk && (() => {
        const [cx, cy] = d.chunk!;
        return <rect class="bm-land" x={X(cx * 8)} y={Y(cy * 6 + 5)} width={8 * S} height={6 * S} />;
      })()}
      {m.buildings.filter((b) => !moved.has(b.id) && !d.removed.some((x) => x.id === b.id)).map((b) =>
        <g key={b.id} class={`bm-b${d.upgraded.includes(b.id) ? ' bm-up' : ''}`}>{cellRects(baseCells?.[b.id] ?? b.cells, 'bm-cell', RES_FILL[b.type] ?? ROLE_FILL[b.role] ?? 'var(--r-other)')}</g>)}
      {d.removed.length > 0 && <g class="bm-removed">{d.removed.map((x) => cellRects(x.cells, 'bm-cell'))}</g>}
      {d.moves.map((mv) => (
        <g key={`mv${mv.id}`}>
          <g class="bm-ghost">{cellRects(mv.from, 'bm-cell')}</g>
          <g class="bm-moved">{cellRects(mv.to, 'bm-cell', RES_FILL[mv.type] ?? 'var(--r-other)')}</g>
          <line class="bm-path" x1={X(mv.from[0][0]) + S / 2} y1={Y(mv.from[0][1]) + S / 2} x2={X(mv.to[0][0]) + S / 2} y2={Y(mv.to[0][1]) + S / 2} />
        </g>
      ))}
      {d.added.map((a) => <g key={`add${a.id}`} class="bm-added">{cellRects(a.cells, 'bm-cell')}</g>)}
    </svg>
  );
}

function Order({ steps, hph }: { steps: BuyStep[]; hph: number }) {
  return (
    <div class="buy-order">
      <h3>In this order</h3>
      <p class="hint">Each step is scored again on the town after the steps before it (so a second and a third of the same building are valued with the first already there), and waits for the stock your income brings.</p>
      <ol>
        {steps.map((s) => (
          <li key={s.step}>
            <span class="step-no">{s.step}</span>
            <div>
              <div class="bo-when">{s.wait_h < 1e-9 ? 'Now' : `After ${s.harvests} harvest${s.harvests === 1 ? '' : 's'} (${duration(s.wait_h)} more play)`}</div>
              <div class="bo-what"><b>{s.label}</b> · {costText(s.cost as Cost)} · <b class="gain">{signedH(s.gain_h)}/h</b>{s.payback_h != null ? ` · pays back in ${duration(s.payback_h)}` : ''}</div>
              {s.also.length > 0 && <div class="bo-also muted">Also scored then: {s.also.slice(0, 4).map((a) => `${a.label} ${signedH(a.gain_h)}/h`).join(' · ')}</div>}
            </div>
          </li>
        ))}
      </ol>
      <p class="hint">At {num1(hph)} harvests an hour.</p>
    </div>
  );
}
