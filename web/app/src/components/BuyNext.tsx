// Buy next: new buildings, upgrades and land in one ranked list (tools/buy_next.py, run by engine-rs in WebAssembly in its own
// worker), the order of the next purchases, and per row the town before and after it.
import { useEffect, useLayoutEffect, useMemo, useRef, useState } from 'preact/hooks';
import { createPortal } from 'preact/compat';
import type { BuyDetail, BuyNextProgress, BuyRow, BuyStep, Cell, Cost, MapInfo, Res } from '../engine';
import type { MarketAdvice } from '../engine/engine-types';
import { RES, RES_NAME } from '../lib/appdata';
import { autoPick, buyAll, buyCtx, ownedText, relaidMoves, rowBuy, sellAll, stackAt, stackNs, type Rm, type RowBuy } from '../lib/autobuy';
import { bulkRows, bulkTitle, isBulk } from '../lib/bulk';
import { addEntry, basketClash, groupTitle, landPriced, shortTitle, stockAfter, type BasketEntry } from '../lib/basket';
import { setDemoStock } from '../lib/autobuyDemo';
import { nextGives } from '../lib/upgrades';
import { boughtWords, buyCostText, buyPhaseText, buyTimeText, holdIds, holdOrder, keptText, plainWhy, waitText, rankRows, requestKey, shortWhy } from '../lib/buynext';
import { autoTry, buyAuto, buyState, currentBuyRequest, ensureBuyNext, rankBy, stopBuyNext } from '../lib/buyStore';
import { costText, duration, num, num1 } from '../lib/format';
import { helperJob, helperStatus, map, readyHelper, reducedMotion, town } from '../state';
import { buyControl, BuySheet, type BuyAsk } from './BuyHelper';
import { BuildingIcon, ResIcon, UIIcon } from './Icon';
import { buyActions, rowStep, stepDetail, type BuyAction } from '../lib/buyActions';
import { placeText, rowTargets, PLOT_W, PLOT_H } from '../lib/place';

export { cadence } from '../lib/buynext';

/** The run's value of one gold (out.values.kGold): gains are shown in gold. Set by the panel as it renders. */
let perGold = 1;

function signedH(v: number): string {
  return `${v >= 0 ? '+' : '−'}${num1(Math.abs(v))}`;
}

/** A gain in the engine's values (gain_h, upgrade_gain_h), shown in gold. */
function signedGain(v: number): string {
  return signedH(v / perGold);
}

/** A gain's colour, one rule for every row (5 Dec: a loss was green): above zero green, a loss red, nothing muted. */
const gainTone = (v: number | null | undefined): string => (v == null || v > 0 ? '' : v < 0 ? ' is-down' : ' is-flat');

/** "1 wheat = 20 gold, 1 wood = 25 gold, 1 stone = 20 gold": what the engine counts a unit as (out.values_gold). */
function worthLine(vg: Record<string, number> | undefined): string | null {
  if (!vg) return null;
  const parts = RES.filter((r) => r !== 'kGold' && vg[r] != null).map((r) => `1 ${RES_NAME[r]} = ${num1(vg[r])} gold`);
  return parts.length ? parts.join(', ') : null;
}

/** "what the Market pays for what you make a day": the tooltip's numbers per resource (MarketAdvice.daily). */
function dailyNote(m: MarketAdvice | null | undefined): string | null {
  const d = m?.daily;
  if (!d) return null;
  const parts = RES.filter((r) => d[r] && d[r]!.price != null).map((r) => {
    const x = d[r]!;
    const sold = x.orders.reduce((a, q) => a + q, 0);
    return `${RES_NAME[r]}: about ${num(x.units)} a day; selling ${num(sold)} a day earns the most, ${num1(x.price!)} gold a unit of what you make`;
  });
  const basis = m?.harvests_a_day_from === 'recent' && m.harvests_a_day_source ? ` (recent play: ${m.harvests_a_day_source})`
    : m?.harvests != null && m?.days != null ? ` (your average: ${num(m.harvests)} harvests in ${num(m.days)} game days)` : '';
  return parts.length ? `${parts.join('. ')}. A game day is a finished run${basis}. Each sale lowers the price; it recovers by half when a game day passes, not while the game is closed.` : null;
}

/** The Market: upgrade it first when that pays, then the sales that pay (MarketAdvice), and "Sell all stone" (the maintainer,
 *  5 Dec): the stock past what the box keeps for what you buy next and the full plan (director, 5 Dec: never sell what the
 *  plan still needs), in one go through the helper, its gold shown by the helper's check before anything is written. */
function MarketTip({ m, stone, onSell }: { m: MarketAdvice; stone: number; onSell: () => void }) {
  const sales = m.sales.filter((s) => s.pays);
  const kept = m.kept ?? [];
  const waits = m.waits ?? [];
  const stoneWait = waits.find((w) => w.res === 'kStone' && w.price_now < w.at_price);
  // what the box keeps of the stone for what you buy next and the full plan (buynext.rs market_advice): never sold
  const stoneKeep = Math.min(stone, m.keep?.kStone ?? 0);
  const spare = Math.floor(stone - stoneKeep);
  if (!sales.length && !kept.length && !waits.length && spare < 1) return null;
  const atMax = m.upgrade_first || m.level >= m.max_level;
  const when = m.upgrade_harvests == null ? 'once a harvest hits it' : m.upgrade_harvests === 0 ? 'now' : `in about ${m.upgrade_harvests} harvest${m.upgrade_harvests === 1 ? '' : 's'}`;
  return (
    <div class="buy-market" role="note">
      <h3>At the Market</h3>
      <ol>
        {m.upgrade_first && (
          <li>Upgrade the Market to level {m.max_level} first: {num(m.upgrade_gold)} gold and {num(m.upgrade_bp)} build points, done {when}. The sales below then pay {num(m.upgrade_adds)} gold more.</li>
        )}
        {sales.map((s) => (
          <li key={s.res}>Sell {num(s.qty)} {RES_NAME[s.res as Res]} in one order: <b class="gain">+{num(atMax ? s.gold_max : s.gold_now)} gold</b> at {num(atMax ? s.price_max : s.price_now)} each (the game prices a whole order at the price before it; keeps {num(s.keep)} for {s.keep_for === 'plan' ? 'your full plan' : 'what you buy next'}; it then sells for {num(s.price_after)})</li>
        ))}
        {kept.map((k) => <li key={`keep:${k.res}`}>{keptText(k)}</li>)}
        {waits.map((w) => <li key={`wait:${w.res}`}>{waitText(w)}</li>)}
      </ol>
      {spare >= 1 && (
        <p class="buy-sell">
          <button type="button" class="btn btn-s btn-buy" title="Sell the stone your full plan does not need, in the game's own orders (biggest first, each at the price before it). The helper shows the gold before you confirm." onClick={onSell}>{stoneKeep >= 1 ? `Sell ${num(spare)} spare stone` : `Sell all ${num(spare)} stone`}</button>
          {stoneKeep >= 1 && <small> Keeps {num(stoneKeep)} for what you buy next and your full plan.</small>}
          {stoneWait && <small> The price is {num(stoneWait.price_now)} now; it is back to {num(stoneWait.at_price)} {stoneWait.price_days ? `in about ${num(stoneWait.price_days)} game day${stoneWait.price_days === 1 ? '' : 's'}` : 'soon'}.</small>}
        </p>
      )}
    </div>
  );
}

function affordText(r: BuyRow): string {
  if (r.afford_now) return 'Now';
  // "upgrade all" the stock pays only part of: how many now
  if (r.afford_count && r.count) return `${r.afford_count} of ${r.count} now`;
  if (r.afford_harvests == null) return 'Not at this income';
  return `In ${r.afford_harvests} harvest${r.afford_harvests === 1 ? '' : 's'}`;
}

/** Rows shown while they still stream in. */
const STREAM = 12;

export function BuyNextPanel() {
  const t = town.value!;
  const req = currentBuyRequest();
  const key = req ? requestKey(req) : '';
  const [open, setOpen] = useState<string | null>(null);
  // the run is the app's (lib/buyStore): this only makes sure there is one for the town and settings as they are
  useEffect(() => { ensureBuyNext(); }, [t, key]);
  const s = buyState.value;
  const prog = s?.prog ?? null, view = s?.view ?? null;
  // while it runs: the ranking so far
  const out = view?.out ?? prog?.soFar;
  const skipped = view?.skipped ?? [], unchecked = view?.unchecked ?? [];
  let rows = out ? rankRows(out.rows, rankBy.value) : [];
  perGold = out?.values?.kGold && out.values.kGold > 0 ? out.values.kGold : 1;
  const worth = worthLine(out?.values_gold);
  // hand aim: the first answer stands while the rest are checked closely (out.rest), each row filled in where it is; the
  // list is ranked again once at the end, and not while the pointer is on it (4 Dec, director: no jumping under the mouse)
  const rest = !view && out?.rest ? out.rest : null;
  const frozen = useRef<{ key: string; by: string; order: string[][] } | null>(null);
  const [overList, setOverList] = useState(false);
  if (frozen.current && (frozen.current.key !== key || frozen.current.by !== rankBy.value)) frozen.current = null;
  if (rest && !frozen.current) frozen.current = { key, by: rankBy.value, order: rows.map((r) => holdIds(r)) };
  if (frozen.current && !rest && !prog && !overList) frozen.current = null;
  if (frozen.current) rows = holdOrder(rows, frozen.current.order, out?.rest?.was);
  const close = rows.filter((r) => !r.rough);
  // one ranked list (4 Dec: no "scored roughly" expander). While it runs: the closely checked rows, or while
  // there are none the best rough ones. When it is done: every row (helper aim checks every row closely; with hand aim
  // the rows only scored roughly come last, marked rough, and can be bought like the others)
  const first = (view && !prog) || rest ? rows : close.length ? close : rows.slice(0, STREAM);
  // "Bulk upgrades" (5 Dec: the bulk rows were hard to find): Replace all, Upgrade all and Buy N of a tile in
  // their own group near the top, one short line each, and out of the ranked list (lib/bulk). Every one, whatever its rank.
  const ranked = first.filter((r) => !isBulk(r));
  const bulk = bulkRows([...rows, ...(out?.unranked ?? [])]);
  // buying it through the helper on the game PC (lib/autobuy): each row's button, Buy all, and the sheet that asks first
  const h = readyHelper.value;
  const control = buyControl(h, helperStatus.value);
  const ctx = useMemo(() => buyCtx(t.buildings), [t]);
  const stock = (out?.stock ?? {}) as Rm;
  useEffect(() => { if (h?.mock && out) setDemoStock(stock); }, [h, out]);
  // the basket (lib/basket, the maintainer 4 Dec): Buy adds a row, its button then reads Added (press again to take it out),
  // and one sheet asks for the lot. Without a helper that can buy, a press opens the sheet that says how to get one.
  const [basket, setBasket] = useState<BasketEntry[]>([]);
  // "Buy N" rows: the N the player picked, by row (none: the row's own N, the one that gains the most)
  const [stackN, setStackN] = useState<Record<string, number>>({});
  const [info, setInfo] = useState(false);
  // the sheet shows a job the helper took (the basket is then empty); each new sheet is a fresh one (key)
  const [busy, setBusy] = useState(false);
  const [sheet, setSheet] = useState(0);
  const relaid = relaidMoves(out);
  // each plot priced after the plots of the rows before it
  const priced = landPriced(basket);
  const left = stockAfter(stock, priced);
  const inBasket = new Set(basket.map((e) => e.key));
  const fresh = () => { autoFrom.current = null; if (busy || info) { setBusy(false); setInfo(false); setSheet((n) => n + 1); } };
  const all = out && view && !prog ? buyAll(out, rows, ctx) : null;
  const allWhy = !all ? 'When the ranking is done' : all.items.length ? null : all.stop ? `${all.stop.label}: ${all.stop.why}` : 'Nothing to buy';
  // a row as the basket holds it (a press, or Buy by itself)
  const entryOf = (r: BuyRow, b: RowBuy): BasketEntry => ({
    key: r.key, title: b.of ? groupTitle(r.label, b.of.k, b.of.n) : placeText(map.value, shortTitle(r.label ?? r.name)) || r.name,
    items: b.items, moves: b.moves, cost: b.cost,
    note: b.of && b.of.k < b.of.n ? `Your resources pay for ${b.of.k} of the ${b.of.n}; the rest wait for more.` : null,
  });
  // Buy by itself (lib/buyStore buyAuto): the sheet it opened confirms on its own; any press of the player's is theirs
  const [autoGo, setAutoGo] = useState(false);
  const [autoWhy, setAutoWhy] = useState<string | null>(null);
  // the town Buy by itself bought on: its job's sheet stays until that town's purchase reloads the town (review of #258)
  const autoFrom = useRef<typeof t | null>(null);
  const pressRow = (r: BuyRow, b: RowBuy) => {
    setAutoGo(false);
    if (control !== 'ready') { setBusy(false); setInfo(true); setSheet((n) => n + 1); return; }
    fresh();
    if (inBasket.has(r.key)) { setBasket(basket.filter((e) => e.key !== r.key)); return; }
    // a row that conflicts with rows in the basket replaces them (lib/basket addEntry): the basket never holds both
    setBasket(addEntry(basket, entryOf(r, b), map.value).entries);
  };
  const pressAll = () => {
    if (!all) return;
    setAutoGo(false);
    if (control !== 'ready') { setBusy(false); setInfo(true); setSheet((n) => n + 1); return; }
    fresh();
    setBasket([{
      key: '*all', title: 'Buy all you can afford', items: all.items, moves: all.moves, cost: all.cost,
      note: [all.skipped ? `${all.skipped} replacement${all.skipped === 1 ? '' : 's'} left for you to do in the game.` : '',
        all.stop ? `Stops before “${all.stop.label}”: ${all.stop.why}.` : ''].filter(Boolean).join(' ') || null,
    }]);
  };
  // "Sell all stone": one sale of the whole stock, on the same sheet (the helper's check prices it before it is written)
  const pressSell = () => {
    setAutoGo(false);
    if (control !== 'ready') { setBusy(false); setInfo(true); setSheet((n) => n + 1); return; }
    const s = sellAll('kStone', stock, !!out?.market_advice, out?.market_advice?.keep?.kStone ?? 0);
    if (!s.ok) return;
    fresh();
    setBasket([{ key: '*sell-kStone', title: `Sell ${num(s.qty)} stone`, items: [s.item], moves: [], cost: { kStone: s.qty },
      note: 'The Market prices each order at the price before it; the biggest orders go first. The gold is the helper\'s count before you confirm.' }]);
  };
  const closeSheet = () => { setBasket([]); setBusy(false); setInfo(false); setAutoGo(false); autoFrom.current = null; };
  // The basket panel takes its width from the page (styles: body:has(.buy-sheet) .screen), so the rows reflow when it
  // opens or closes; the row the player pressed (else the first row in view) is kept where it was on screen (the maintainer,
  // 5 Dec: Buy / Added must not move the page). Measured at the press, put back in the commit that adds or removes it.
  const sheetOpen = basket.length > 0 || busy || (info && control !== 'ready');
  const anchor = useRef<{ el: Element; top: number; at: number } | null>(null);
  useEffect(() => {
    const mark = (e: Event) => {
      const t = e.target instanceof Element ? e.target : null;
      const el = t?.closest('.buy-rank > .buy-row')
        ?? [...document.querySelectorAll('.buy-rank > .buy-row')].find((r) => r.getBoundingClientRect().top >= 76);
      anchor.current = el ? { el, top: el.getBoundingClientRect().top, at: Date.now() } : null;
    };
    addEventListener('pointerdown', mark, true);
    addEventListener('keydown', mark, true);
    return () => { removeEventListener('pointerdown', mark, true); removeEventListener('keydown', mark, true); };
  }, []);
  useLayoutEffect(() => {
    const a = anchor.current;
    anchor.current = null;
    if (!a || Date.now() - a.at > 3000 || !a.el.isConnected) return;
    const d = a.el.getBoundingClientRect().top - a.top;
    if (Math.abs(d) > 0.5) scrollBy(0, d);
  }, [sheetOpen]);
  // Buy by itself: once per finished ranking (not one stopped early), with a helper that can buy, nothing else on the
  // sheet and no helper job running: the top row, as autoPick allows it, goes into the basket and the sheet buys it
  // after the helper's own check of the save (the same check and refusals as a press of Buy)
  const ended = !!(s && view && !prog && !view.stopped);
  const running = !!(helperJob.value && !helperJob.value.over);
  useEffect(() => {
    if (!buyAuto.value || !ended || !s || control !== 'ready' || running) return;
    // its own finished job's sheet gives way once the town it bought on is gone (the purchase reloaded it)
    if (busy && autoFrom.current && autoFrom.current !== s.town) { autoFrom.current = null; setBusy(false); setAutoGo(false); return; }
    if (basket.length || busy || info) return;
    if (!autoTry(s.town, s.key)) return;
    const p = autoPick(rows, stock, ctx);
    if (!p.ok) { setAutoWhy(p.why); return; }
    setAutoWhy(null);
    setBasket([entryOf(p.row, p.buy)]);
    setAutoGo(true);
    setSheet((n) => n + 1);
  }, [buyAuto.value, ended, s?.town, s?.key, control, running, basket.length, busy, info]);
  const ask: BuyAsk = { entries: priced, relaid, at: ctx.at };
  const clash = priced.length ? basketClash(priced, stock, ctx, map.value, relaid) : null;
  const item = (r0: BuyRow, i: number, title?: string) => {
    const r = stackAt(r0, stackN[r0.key]);
    return (
      <BuyItem key={r.key} r={r} i={i} open={open === r.key} onToggle={() => setOpen(open === r.key ? null : r.key)}
        detail={r.count === r0.count ? view?.details[r.key] : undefined} waiting={!view} mapInfo={map.value} baseCells={view?.baseCells ?? null}
        buy={rowBuy(view && !prog && r.rough ? { ...r, rough: false } : r, left, ctx)} added={inBasket.has(r.key)} onBuy={pressRow} owned={title ?? ownedText(r, t.buildings)} checking={!!rest && !!r.rough}
        have={r.type ? t.buildings.filter((b) => b.type === r.type).length : 0}
        ns={r.kind === 'stack' ? stackNs(r0) : undefined} own={r0.count}
        onN={(n) => { if (inBasket.has(r.key)) setBasket(basket.filter((e) => e.key !== r.key)); setStackN({ ...stackN, [r.key]: n }); }} />
    );
  };
  return (
    <section class="buy" aria-labelledby="buy-h" aria-busy={prog ? 'true' : 'false'}>
      <div class="rec-head">
        <h2 id="buy-h">Buy next</h2>
        <div class="buy-head-acts">
          <label class="buy-auto" title="When a ranking ends, its top purchase is bought through the helper on your game PC, if it pays back and you can afford it. Off by default.">
            <input type="checkbox" role="switch" checked={buyAuto.value} onChange={(e) => { const on = (e.currentTarget as HTMLInputElement).checked; buyAuto.value = on; setAutoWhy(null); if (!on) setAutoGo(false); }} />
            <span>Buy by itself</span>
          </label>
          {!prog && <button type="button" class="btn btn-s" onClick={() => ensureBuyNext(true)}>{s ? 'Run again' : 'Run'}</button>}
          {out && (
            <button type="button" class="btn btn-s btn-primary buy-all" disabled={!!allWhy} title={allWhy ?? 'Buys every recommended purchase you can afford, in order, through the helper on your game PC'}
              aria-haspopup="dialog" data-track="buy_all" onClick={pressAll}>Buy all{all && all.steps.length > 0 ? <span class="buy-all-n">{all.steps.length}</span> : null}</button>
          )}
        </div>
      </div>
      {/* the sheet docks at the foot of the window, outside the page's flow (5 Dec: Buy / Added must not move the
          page): a press changes no height above the rows and scrolls nothing */}
      {sheetOpen && typeof document !== 'undefined' && createPortal(
        <BuySheet key={sheet} h={h} control={control} ask={ask} clash={clash} auto={autoGo && buyAuto.value}
          onRemove={(k) => setBasket(basket.filter((e) => e.key !== k))} onStarted={() => { setBusy(true); setBasket([]); if (autoGo) autoFrom.current = s?.town ?? null; }} onClose={closeSheet} />,
        document.body)}
      <div class="buy-by">
        <span id="buy-by-l">Rank by</span>
        <div class="seg" role="radiogroup" aria-labelledby="buy-by-l">
          {(['payback', 'gain'] as const).map((m) => (
            <button key={m} type="button" role="radio" aria-checked={rankBy.value === m} class={rankBy.value === m ? 'is-on' : ''} onClick={() => { rankBy.value = m; }}>
              {m === 'payback' ? 'Payback time' : 'Gain per hour'}
            </button>
          ))}
        </div>
      </div>
      <p class="hint" title={dailyNote(out?.market_advice) ?? undefined}>{worth ? `Counted as gold by how much you still need them${boughtWords(out?.plan)}${out?.market_advice?.daily ? ` and what the Market pays for what you make a game day (assumes ~${num1(out.market_advice.harvests_a_day ?? 0)} harvests between runs, ${out.market_advice.harvests_a_day_from === 'recent' ? 'your recent play' : 'your average so far'})` : out?.market ? ' and what the Market pays' : ''}: ${worth}.` : 'Wheat, wood and stone count as gold, by how much you need them.'}</p>
      {buyAuto.value && control !== 'ready' && <p class="buy-note" role="note">Buy by itself needs the helper on your game PC.</p>}
      {buyAuto.value && control === 'ready' && autoWhy && <p class="buy-note" role="status">Buy by itself bought nothing: {autoWhy}.</p>}
      {prog && <Working key={s!.key} p={prog} onStop={stopBuyNext} />}
      {s?.error && <p class="error" role="alert">{s.error} <button type="button" class="btn btn-s" onClick={() => ensureBuyNext(true)}>Try again</button></p>}
      {s?.stoppedEmpty && <p class="buy-note" role="status">Stopped before anything was scored.</p>}
      {view?.stopped && <p class="buy-note" role="status">Stopped early: this is the ranking until then.</p>}
      {skipped.length > 0 && <p class="buy-note" role="note">Left out, simulating it took too long: {skipped.slice(0, 5).join(', ')}{skipped.length > 5 ? ` and ${skipped.length - 5} more` : ''}.</p>}
      {unchecked.length > 0 && <p class="buy-note" role="note">Scored roughly only, the closer look took too long: {unchecked.join(', ')}.</p>}
      {out && (
        <>
          {bulk.length > 0 && (
            <section class="buy-bulk" aria-labelledby="buy-bulk-h">
              <h3 id="buy-bulk-h">Bulk upgrades</h3>
              <ol class="buy-rank">{bulk.map((r) => item(r, -1, bulkTitle(stackAt(r, stackN[r.key]).label)))}</ol>
            </section>
          )}
          {out.market_advice && <MarketTip m={out.market_advice} stone={Math.floor((stock.kStone ?? 0) + 1e-9)} onSell={pressSell} />}
          {/* no stuck-worker box (5 Dec: his live harvests of that layout had nobody stuck): the engine still
              counts it for the search (out.now.trapped), lib/buynext trapText still words it, the page does not show it */}
          {ranked.length ? (
            <>
              <div class="buy-main buy-head" aria-hidden="true">
                <span /><span>Purchase</span><span>Cost</span><span class="buy-gain">Gain an hour, in gold</span><span class="buy-pay">Pays back in</span><span>Can you buy it?</span>
              </div>
              {rest && <p class="buy-note" role="status">Checking the other {rest.total} closely: {rest.done} done. The list keeps its order until then.</p>}
              <ol class="buy-rank" onPointerEnter={() => setOverList(true)} onPointerLeave={() => setOverList(false)}>{ranked.map((r, i) => item(r, i))}</ol>
            </>
          ) : bulk.length ? null : <p class="muted">{prog || view?.stopped ? 'Nothing worth buying found yet.' : 'Nothing you can buy would bring in more right now.'}</p>}
          {out.order.length > 0 && <Order key={out.order.map((x) => x.key).join()} steps={out.order} rows={out.rows} details={view?.details ?? null} mapInfo={map.value} baseCells={view?.baseCells ?? null} />}
          {out.unvalued.length > 0 && (
            <details class="buy-more buy-unvalued">
              <summary>Help your runs, not your income ({out.unvalued.length})</summary>
              <ul>
                {out.unvalued.map((r) => (
                  <li key={r.key}>
                    <span class="buy-label">{r.type && <BuildingIcon type={r.type} size={18} />}{placeText(map.value, r.label)}</span>
                    <span class="buy-cost">{costText(r.cost as Cost)}</span>
                    <span class={`tag ${r.afford_now ? 'tag-afford' : 'tag-short'}`}>{affordText(r)}</span>
                    {r.text && r.text.length > 0 && <span class="buy-why">{r.text.join(' · ')}</span>}
                  </li>
                ))}
              </ul>
            </details>
          )}
          {out.dismantle.length > 0 && (
            <details class="buy-more">
              <summary>Only by removing a trophy, idol or stat building ({out.dismantle.length})</summary>
              <ul>{[...out.dismantle].sort((a, b) => (b.gain_h ?? 0) - (a.gain_h ?? 0)).map((r) => <li key={r.key}>{placeText(map.value, r.label)}: <b class={`gain${gainTone(r.gain_h)}`}>{signedGain(r.gain_h ?? 0)}/h</b> for {costText(r.cost as Cost)}</li>)}</ul>
            </details>
          )}
          {out.harvesters.length > 0 && (
            <details class="buy-more">
              <summary>Would a higher Farm or Lumberyard level help?</summary>
              <ul>{out.harvesters.map((h) => <li key={h.id}>{h.name} (level {h.level}): {h.tiles === 0 ? 'nothing in its range'
                : h.saturated ? 'no, it already takes all its tiles grow. More or better tiles in its range would help' : 'yes, its tiles grow more than it takes'}</li>)}</ul>
            </details>
          )}
          {(out.levels?.length ?? 0) > 0 && (
            <details class="buy-more">
              <summary>When a character levels up ({out.levels!.length})</summary>
              <ul>{out.levels!.map((r) => <li key={r.key}><span>{placeText(map.value, r.label) || r.name}</span>: <b class={`gain${gainTone(r.gain_h)}`}>{signedGain(r.gain_h ?? 0)}/h</b></li>)}</ul>
            </details>
          )}
          {out.unranked.length > 0 && view && (
            <details class="buy-more">
              <summary>Not worth it, or no room ({out.unranked.length})</summary>
              <ul>{out.unranked.map((r) => <li key={r.key}><span>{placeText(map.value, r.label) || r.name}</span>: <span class="muted">{r.skip ?? (r.gain_h !== undefined ? `${signedGain(r.gain_h)}/h` : '')}</span></li>)}</ul>
            </details>
          )}
        </>
      )}
    </section>
  );
}

/** The run's progress: what it is doing (n of m), about how long is left, and Stop, which keeps the ranking so far. */
function Working({ p, onStop }: { p: BuyNextProgress; onStop: () => void }) {
  const pct = Math.round(p.frac * 100);
  const [asked, setAsked] = useState(false);
  return (
    <div class="buy-working">
      <span class="buy-dig" aria-hidden="true"><i /><i /><i /></span>
      <div class="live-time">
        <span class="buy-phase" role="status">{buyPhaseText(p)}</span>
        <div class="meter is-live" role="progressbar" aria-label="Buy next progress" aria-valuemin={0} aria-valuemax={100} aria-valuenow={pct}>
          <span style={{ transform: `scaleX(${p.frac})` }} />
        </div>
        <span class="live-time-text">{buyTimeText(p)}</span>
      </div>
      <button type="button" class="btn btn-s" disabled={asked} title="Stop now and keep the ranking so far" onClick={() => { setAsked(true); onStop(); }}>{asked ? 'Stopping…' : 'Stop'}</button>
    </div>
  );
}

function BuyItem({ r, i, open, onToggle, detail, waiting, mapInfo, baseCells, buy, added, onBuy, owned, have, checking, ns, own, onN }: { r: BuyRow; i: number; open: boolean; onToggle: () => void; detail?: BuyDetail; owned: string | null;
  /** a "Buy N" row: the N it was scored at, its own N, and a pick */
  ns?: number[]; own?: number; onN?: (n: number) => void;
  /** in the basket: the button reads Added and a press takes it out */
  added: boolean;
  /** hand aim: the row is still being checked closely (out.rest) */
  checking?: boolean;
  /** how many of the row's building the town has (the count on the row's left; an upgrade row's title says it) */
  have: number;
  waiting: boolean; mapInfo: MapInfo | null; baseCells: Record<number, Cell[]> | null; buy: RowBuy; onBuy: (r: BuyRow, b: RowBuy) => void }) {
  const id = `buy-d-${i}`;
  const icon = r.type ?? r.from_type ?? 'kLand';
  // one line (4 Dec: "too much text"): an upgrade says how many you have and what its next level gives; any other row its label
  // and its gain in a few words. The whole of it is the tooltip; the detail says the rest.
  const title = owned ?? placeText(mapInfo, r.label);
  // what the row points at, lit up on a small map of the town while the pointer or the focus is on it (the open row has
  // its own before / after map)
  const [hot, setHot] = useState(false);
  const targets = mapInfo && hot && !open ? rowTargets(mapInfo, r) : null;
  // where it shows (5 Dec: over the following rows, near the cursor): by the pointer, or under the row's title when the
  // row has the focus without it; moved with the pointer without a render
  const pt = useRef<{ x: number; y: number } | null>(null);
  const rowEl = useRef<HTMLButtonElement>(null);
  const locEl = useRef<HTMLDivElement>(null);
  const at = (e: PointerEvent) => { pt.current = { x: e.clientX, y: e.clientY }; placeLocator(locEl.current, pt.current, rowEl.current); };
  const sub = owned && r.type && r.level != null ? nextGives(r.type, r.level - 2) : open ? shortWhy(r) : '';
  return (
    <li class={`buy-row kind-${r.kind}${open ? ' is-open' : ''}${r.unlock ? ' is-unlock' : ''}`} style={reducedMotion.value ? undefined : { animationDelay: `${Math.min(i, 12) * 40}ms` }}>
      <button ref={rowEl} type="button" class="buy-main" aria-expanded={open} aria-controls={id} onClick={onToggle}
        onPointerEnter={(e) => { at(e); setHot(true); }} onPointerMove={at} onPointerLeave={() => { pt.current = null; setHot(false); }}
        onFocus={() => setHot(true)} onBlur={() => setHot(false)}>
        <span class="rank-no">{i >= 0 ? i + 1 : '·'}</span>
        <span class="buy-what" title={[title, sub].filter(Boolean).join(' · ')}>
          <span class="buy-label">{/* how many you have already, on the row's left (4 Dec audit); an upgrade row's title starts with it */}
            {/* how many of that building the town has, said as such (5 Dec: "×127" read as a stack size) */}
            {/* not on a replacement: its own text counts both kinds ("Replace all 41 Boulders with 41 Granite Slabs") */}
            {!owned && have > 0 && r.kind !== 'replace' && <span class="buy-have" title={`You have ${num(have)} of these already`}>{num(have)} owned</span>}
            {r.type || r.from_type ? <BuildingIcon type={icon} size={22} /> : <span class="land-glyph" aria-hidden="true" />}<span class="buy-title">{title}</span>{r.unlock && <span class="tag tag-kind">Unlock first</span>}</span>
          {sub && <span class="buy-why">{sub}</span>}
        </span>
        <span class="buy-cost" title="What it costs">{buyCostText(r.cost as Cost)}</span>
        <span class={`buy-gain${gainTone(r.gain_h)}`} title="How much more your town makes an hour with it, in gold (wheat, wood and stone at the values above)"><b>{signedGain(r.gain_h ?? 0)}</b><small>/h</small>
          {r.rough && (checking
            ? <small class="buy-today is-checking" title="Scored roughly for now: its closer check is running">checking…</small>
            : <small class="buy-today" title="Scored roughly, on the layout as it is: its closer check did not finish">rough</small>)}</span>
        <span class="buy-pay" title="How long it takes to earn back its cost">{r.payback_h == null ? 'never' : r.payback_h <= 0 ? 'at once' : duration(r.payback_h)}<small class="narrow"> to pay back</small></span>
        <span class={`tag ${r.afford_now ? 'tag-afford' : 'tag-short'}`}>{affordText(r)}</span>
      </button>
      <div class={`buy-act${ns && ns.length > 1 ? ' has-n' : ''}`}>
        {/* "Buy N": fewer / more, each N a town the engine checked (its cost, gain and payback are that N's) */}
        {ns && ns.length > 1 && onN && (() => {
          const k = Math.max(0, ns.indexOf(r.count ?? own ?? ns[0]));
          return (
            <span class="buy-n" role="group" aria-label={`How many: ${r.count}`}>
              <button type="button" class="btn btn-s buy-n-b" disabled={k <= 0} aria-label="Fewer" title={k > 0 ? `${ns[k - 1]}` : undefined} onClick={() => onN(ns[k - 1])}>−</button>
              <b class="buy-n-v" aria-live="polite">{r.count}</b>
              <button type="button" class="btn btn-s buy-n-b" disabled={k >= ns.length - 1} aria-label="More" title={k < ns.length - 1 ? `${ns[k + 1]}` : undefined} onClick={() => onN(ns[k + 1])}>+</button>
            </span>
          );
        })()}
        {/* one line: a button that cannot be pressed says why on its face (the whole reason in its tooltip) */}
        {added ? (
          <button type="button" class="btn btn-s btn-added" aria-pressed="true" title="In your basket: press to take it out" onClick={() => onBuy(r, buy)}>
            <UIIcon name="check" /> Added</button>
        ) : (
          <button type="button" class={`btn btn-s${buy.why ? ' buy-no' : ' btn-buy'}`} disabled={!!buy.why}
            aria-label={buy.why ? `${buy.label}: ${buy.why}` : undefined} title={buy.why ?? 'Add it to your basket'} onClick={() => onBuy(r, buy)}>
            {buy.why ? <span class="buy-act-why">{buy.why.charAt(0).toUpperCase() + buy.why.slice(1)}</span>
              : buy.of && buy.of.k < buy.of.n ? `${buy.label} ${buy.of.k}/${buy.of.n}` : buy.label}</button>
        )}
      </div>
      {targets && (targets.chunk || targets.ids.length > 0 || targets.cells.length > 0) && typeof document !== 'undefined' && createPortal(
        <Locator m={mapInfo!} t={targets} el={locEl} place={() => placeLocator(locEl.current, pt.current, rowEl.current)} />, document.body)}
      {open && !detail && waiting && <p class="hint buy-detail">The before and after view comes when the run ends or you press Stop.</p>}
      {open && !detail && !waiting && r.kind === 'stack' && <p class="hint buy-detail">The before and after view is for {own}, the number that gains the most.</p>}
      {open && detail && <div id={id} class="buy-detail"><Detail r={r} d={detail} mapInfo={mapInfo} baseCells={baseCells} /></div>}
    </li>
  );
}

const RATE_ROWS: [Res, string][] = RES.map((r) => [r, `${RES_NAME[r][0].toUpperCase()}${RES_NAME[r].slice(1)} per hour`]);

/** What to do in the game, in order (land, removals, moves, the purchase); nothing when it is the purchase alone. */
function Actions({ acts }: { acts: BuyAction[] }) {
  if (acts.length < 2) return null;
  return (
    <ol class="bo-acts" aria-label="In the game, in this order">
      {acts.map((a, j) => <li key={j} class={`bo-act bo-${a.kind}`}><span class="bo-n">{j + 1}</span>{a.text}</li>)}
    </ol>
  );
}

function Detail({ r, d, mapInfo, baseCells }: { r: BuyRow; d: BuyDetail; mapInfo: MapInfo | null; baseCells: Record<number, Cell[]> | null }) {
  const hb = d.before.harvest, ha = d.after.harvest;
  const acts = mapInfo ? buyActions(mapInfo, rowStep(r), r, d) : [];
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
            {hb && ha && <tr><th scope="row">Gold Mine gold per harvest</th><td class="n">{num1(hb.gold)}</td><td class="n">{num1(ha.gold)}</td><td class="n">{signedH(ha.gold - hb.gold)}</td></tr>}
            {hb && ha && <tr><th scope="row">Build points per harvest</th><td class="n">{num1(hb.bp)}</td><td class="n">{num1(ha.bp)}</td><td class="n">{signedH(ha.bp - hb.bp)}</td></tr>}
            <tr class="total"><th scope="row">All of it per hour, counted in gold</th><td class="n">{num1(d.before.value / perGold)}</td><td class="n">{num1(d.after.value / perGold)}</td><td class="n up">{signedGain(d.after.value - d.before.value)}</td></tr>
          </tbody>
        </table>
        {acts.length > 1 ? <h4 class="bo-acts-h">In the game, in this order</h4> : null}
        <Actions acts={acts} />
        <ul class="buy-facts">
          {r.gain_now_h !== undefined && <li>Without moving anything: {signedGain(r.gain_now_h)}/h</li>}
          {/* the re-layout's own gain is never in the row's (buynext.rs relaid: the base re-laid over the same buildings) */}
          {r.relayout_alone_h != null && r.relayout_alone_h > 0.05 && <li>Moving those buildings without buying it: {signedGain(r.relayout_alone_h)}/h, not counted in its gain</li>}
          {r.upgrade_gain_h !== undefined && <li>Upgrading the same tiles instead: {signedGain(r.upgrade_gain_h)}/h</li>}
          {r.why && <li>{placeText(mapInfo, plainWhy(r.why))}</li>}
          {r.staff && <li>Worked by <b>{r.staff}</b>{r.type === 'kGoldMine' ? `: stays home from the harvest (costs ${num1(r.staff_loss_h ?? 0)}/h, the least of the idle characters)` : ' (still harvests)'}</li>}
          {r.bounces != null && <li title="A worker hit: one bounce of a worker off this building in a harvest. Each one brings in some of its resource, or adds to its building work.">Worker hits per harvest: {num(r.bounces)}</li>}
          {r.kind === 'bundle' && r.parts && <li>Together: {r.parts.join('; ')}</li>}
          {r.moves && r.moves.length > 0 && !acts.some((a) => a.kind === 'move') && <li>{placeText(mapInfo, `Makes room by moving ${r.moves.map((m) => `${m.name} #${m.id} to (${m.to[0]},${m.to[1]})`).join(', ')}`)}</li>}
          {r.build_points ? <li>Workers must hit it {num(r.build_points)} times before it is finished</li> : null}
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

/** Where the locator (a box w x h) goes in a window vw x vh: below and right of the pointer at p, flipped to its left or
 *  above where it would leave the window, and always inside it by a margin; without a pointer, under the row's title (or
 *  above the row near the window's foot). */
export function locatorPos(p: { x: number; y: number } | null, row: { left: number; top: number; bottom: number } | null,
  w: number, h: number, vw: number, vh: number): { x: number; y: number } {
  const G = 16, M = 8;
  let x: number, y: number;
  if (p) {
    x = p.x + G; y = p.y + G;
    if (x + w > vw - M) x = p.x - G - w;
    if (y + h > vh - M) y = p.y - G - h;
  } else if (row) {
    x = row.left + 40; y = row.bottom + 4;
    if (y + h > vh - M) y = row.top - 4 - h;
  } else { x = M; y = M; }
  return { x: Math.max(M, Math.min(x, vw - M - w)), y: Math.max(M, Math.min(y, vh - M - h)) };
}

function placeLocator(el: HTMLElement | null, p: { x: number; y: number } | null, row: HTMLElement | null) {
  if (!el) return;
  const q = locatorPos(p, row?.getBoundingClientRect() ?? null, el.offsetWidth, el.offsetHeight, innerWidth, innerHeight);
  el.style.left = `${q.x}px`; el.style.top = `${q.y}px`;
}

/** Where a row's purchase is, on a small map of the town: the plot it buys outlined, the buildings it upgrades or
 *  replaces and the cells it builds on lit up. Shown while the row is pointed at or focused, over the page (portalled). */
function Locator({ m, t, el, place }: { m: MapInfo; t: ReturnType<typeof rowTargets>; el: { current: HTMLDivElement | null }; place: () => void }) {
  useLayoutEffect(place);
  const geo = useMemo(() => {
    let x0 = Infinity, x1 = -Infinity, y0 = Infinity, y1 = -Infinity;
    const take = (x: number, y: number) => { x0 = Math.min(x0, x); x1 = Math.max(x1, x); y0 = Math.min(y0, y); y1 = Math.max(y1, y); };
    for (const [x, y] of m.tiles) take(x, y);
    if (t.chunk) { take(t.chunk[0] * PLOT_W, t.chunk[1] * PLOT_H); take(t.chunk[0] * PLOT_W + PLOT_W - 1, t.chunk[1] * PLOT_H + PLOT_H - 1); }
    return { x0, x1, y0, y1 };
  }, [m, t.chunk]);
  const S = 6;
  const W = (geo.x1 - geo.x0 + 1) * S, H = (geo.y1 - geo.y0 + 1) * S;
  const X = (x: number) => (x - geo.x0) * S, Y = (y: number) => (geo.y1 - y) * S;
  const hit = new Set(t.ids);
  return (
    <div ref={el} class="buy-locator" aria-hidden="true">
      <svg viewBox={`-2 -2 ${W + 4} ${H + 4}`}>
        {m.tiles.map(([x, y]) => <rect key={`t${x},${y}`} class="bl-tile" x={X(x)} y={Y(y)} width={S} height={S} />)}
        {m.buildings.filter((b) => !b.planned).map((b) => (
          <g key={b.id} class={hit.has(b.id) ? 'bl-hit' : 'bl-b'}>
            {b.cells.map(([x, y]) => <rect key={`${x},${y}`} x={X(x) + 0.5} y={Y(y) + 0.5} width={S - 1} height={S - 1}
              fill={hit.has(b.id) ? undefined : RES_FILL[b.type] ?? ROLE_FILL[b.role] ?? 'var(--r-other)'} />)}
          </g>
        ))}
        {t.cells.length > 0 && <g class="bl-new">{t.cells.map(([x, y]) => <rect key={`n${x},${y}`} x={X(x) + 0.5} y={Y(y) + 0.5} width={S - 1} height={S - 1} />)}</g>}
        {t.chunk && <rect class="bl-plot" x={X(t.chunk[0] * PLOT_W) + 1} y={Y(t.chunk[1] * PLOT_H + PLOT_H - 1) + 1} width={PLOT_W * S - 2} height={PLOT_H * S - 2} />}
      </svg>
    </div>
  );
}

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
        // the plot to buy: its tiles, then a red outline over everything with a BUY tag (drawn last, below)
        const [cx, cy] = d.chunk!;
        const tiles: Cell[] = [];
        for (let y = cy * 6; y < cy * 6 + 6; y++) for (let x = cx * 8; x < cx * 8 + 8; x++) tiles.push([x, y]);
        return <g class="bm-land-tiles">{tiles.map(([x, y]) => <rect key={`l${x},${y}`} x={X(x)} y={Y(y)} width={S} height={S} />)}</g>;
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
      {d.chunk && (() => {
        const [cx, cy] = d.chunk!;
        const x = X(cx * 8), y = Y(cy * 6 + 5);
        return (
          <g class="bm-land">
            <rect x={x + 1} y={y + 1} width={8 * S - 2} height={6 * S - 2} />
            <text x={x + 4 * S} y={y + 3 * S} dy="0.35em" text-anchor="middle">BUY</text>
          </g>
        );
      })()}
    </svg>
  );
}

/** The order to buy in, one step at a time: what, when, what it costs and gains, and where on the town (the purchase's
 *  before / after, when the run has it). Each step was scored on the town after the steps before it. */
function Order({ steps, rows, details, mapInfo, baseCells }: { steps: BuyStep[]; rows: BuyRow[]; details: Record<string, BuyDetail> | null; mapInfo: MapInfo | null;
  baseCells: Record<number, Cell[]> | null }) {
  const [i, setI] = useState(0);
  const n = steps.length;
  const k = Math.min(i, n - 1);
  const s = steps[k];
  // the reason in a few words: what it changes an hour (the ranked row's own short line)
  const row = rows.find((r) => r.key === s.key);
  // the ranked row's moves are its own placement's: the step says how many buildings it moves
  const why = row ? shortWhy({ ...row, relaid_moves: s.moves ? s.moves.length : row.relaid_moves }) : '';
  // the step's own picture (it may place the building elsewhere than the ranked row) and what to do in the game, in order
  const d = mapInfo ? stepDetail(mapInfo, s, row, details?.[s.key]) : null;
  const acts = mapInfo ? buyActions(mapInfo, s, row, details?.[s.key]) : [];
  return (
    <section class="buy-order" aria-labelledby="bo-h">
      <header class="bo-head">
        <h3 id="bo-h">In what order to buy</h3>
        <span class="guide-count" aria-live="polite">Step <b>{k + 1}</b> of {n}</span>
        <span class="guide-meter" role="progressbar" aria-label="Purchases" aria-valuemin={1} aria-valuemax={n} aria-valuenow={k + 1}><span style={{ width: `${((k + 1) / n) * 100}%` }} /></span>
      </header>
      <div class="bo-step">
        {mapInfo && d ? (
          <figure class="bo-fig">
            <MiniMap m={mapInfo} d={d} baseCells={baseCells} />
            <figcaption class="bm-key">
              {d.chunk ? <span><i class="k-land" />Land to buy</span> : null}
              {d.removed.length ? <span><i class="k-removed" />Remove</span> : null}
              {d.moves.length ? <span><i class="k-moved" />Moves</span> : null}
              {d.added.length ? <span><i class="k-added" />New</span> : null}
            </figcaption>
          </figure>
        ) : null}
        <div class="bo-text">
          <div class="bo-when">{s.wait_h < 1e-9 ? 'Now' : `After ${s.harvests} harvest${s.harvests === 1 ? '' : 's'}`}</div>
          <p class="guide-what">{placeText(mapInfo, s.label)}</p>
          <p class="bo-what">{buyCostText(s.cost as Cost)} · <b class={`gain${gainTone(s.gain_h)}`}>{signedGain(s.gain_h)}/h</b>{s.payback_h != null ? <> · pays back in {s.payback_h <= 0 ? 'no time' : duration(s.payback_h)}</> : null}</p>
          {why ? <p class="guide-why">{why}</p> : null}
          <Actions acts={acts} />
          <div class="guide-act">
            <button type="button" class="btn" disabled={k === 0} onClick={() => setI(k - 1)}><UIIcon name="prev" /> Back</button>
            <button type="button" class="btn btn-primary btn-l guide-next" disabled={k === n - 1} onClick={() => setI(k + 1)}>Next <UIIcon name="next" /></button>
          </div>
        </div>
      </div>
    </section>
  );
}
