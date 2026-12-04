// Buying what Buy next recommends through the helper on the game PC (asked 4 Dec 2026): the sheet a Buy, Upgrade or
// Buy all press opens. As the top bar's game controls (components/GameControls): without a connected helper it shows
// how to get one, a helper that cannot buy says it needs a newer one, and a real press first shows the exact list and
// what it costs, as the helper's own check of the save finds it (POST /api/buy/check), then asks. Once confirmed the
// job's steps show here and in the top bar's panel (state.trackJob, components/HarvestJob).
import { useEffect, useRef, useState } from 'preact/hooks';
import type { Move } from '../engine/engine-types';
import { HelperError, type BuyCheck, type Helper, type HelperStatus } from '../helper/client';
import { buyHeading, costsByItem, dismantleText, itemText, netText, requestOf, sumCost, type BuyItem, type Rm } from '../lib/autobuy';
import { RES, RES_NAME } from '../lib/appdata';
import { num } from '../lib/format';
import { HELPER_EXE_URL } from '../lib/links';
import { demo, helperJob, map, setPlayMode, trackJob } from '../state';
import { placeText } from '../lib/place';
import { toConnect } from './GameControls';
import { HarvestJob } from './HarvestJob';
import { HelperSteps } from './HelperSteps';
import { UIIcon } from './Icon';

export type BuyControl = 'ready' | 'no-helper' | 'not-offered';
/** A press can buy (a helper that offers it), shows how to get the helper, or says this helper is too old. */
export function buyControl(h: Helper | null, st: HelperStatus | null): BuyControl {
  if (!h || !st) return 'no-helper';
  return st.controls?.buy && h.buyCheck && h.buy ? 'ready' : 'not-offered';
}

/** What a press asks to buy: the items in order, the buildings moved to make room, a line about what is left out. */
export interface BuyAsk { title: string; items: BuyItem[]; moves: Move[]; note: string | null;
  /** the net price as the page counts it (refunds taken off) */
  cost: Rm;
  /** the re-laid town's moves Buy next measured on (lib/autobuy relaidMoves): sent first */
  relaid: Move[];
  /** where a building stands, to name a take-down */
  at: (id: number) => [number, number] | undefined }

const cap = (t: string) => t.charAt(0).toUpperCase() + t.slice(1);
const stockText = (c: Rm) => RES.map((r) => `${num(Math.floor(c[r] ?? 0))} ${RES_NAME[r]}`).join(', ');

export function BuySheet({ h, control, ask, onClose }: { h: Helper | null; control: BuyControl; ask: BuyAsk; onClose: () => void }) {
  const [check, setCheck] = useState<BuyCheck | null>(null);
  const [checkErr, setCheckErr] = useState<string | null>(null);
  const [starting, setStarting] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [jobId, setJobId] = useState<string | null>(null);
  const req = requestOf(ask.items, ask.relaid);
  const reqKey = JSON.stringify(req);
  // the helper's own check of the list on the save on disk (the save can lag the game): what the sheet shows and asks
  useEffect(() => {
    setCheck(null); setCheckErr(null);
    if (control !== 'ready' || !h?.buyCheck || jobId) return;
    let live = true;
    h.buyCheck(req).then((c) => { if (live) setCheck(c); }, (e) => { if (live) setCheckErr((e as Error).message); });
    return () => { live = false; };
  }, [h, control, reqKey]);
  // in view when it opens (a press far down the list), and closed with Escape too
  const box = useRef<HTMLDivElement>(null);
  useEffect(() => { box.current?.scrollIntoView?.({ behavior: 'smooth', block: 'nearest' }); }, [ask]);
  useEffect(() => {
    const k = (e: KeyboardEvent) => { if (e.key === 'Escape') onClose(); };
    addEventListener('keydown', k);
    return () => removeEventListener('keydown', k);
  }, [onClose]);

  const tracked = jobId && h && helperJob.value?.h === h && helperJob.value.id === jobId ? helperJob.value : null;
  const start = async () => {
    if (!h?.buy) return;
    setError(null); setStarting(true);
    let id: string;
    try { id = await h.buy(req); } catch (e) {
      setStarting(false);
      setError(e instanceof HelperError && e.code === 'busy' ? `${e.message} Nothing was bought.` : (e as Error).message);
      return;
    }
    setStarting(false); setJobId(id);
    trackJob(h, id).catch((e) => setError(`Lost touch with the helper: ${(e as Error).message} The purchases may still be running; the top bar follows them.`));
  };

  const ok = check?.ok ? check : null;
  // places in words (lib/place): "the Boulder left of the Farm", never "#12 at (3,4)"; a grid position only without the map
  const mi = map.value;
  const line = (it: BuyItem | undefined, c: Rm | undefined, kind: string) => (!it ? { text: kind, cost: c ?? null, off: false }
    : it.kind === 'dismantle' ? { text: cap(placeText(mi, dismantleText(it, mi ? undefined : ask.at(it.id), c))), cost: null, off: true }
      : { text: placeText(mi, itemText(it)), cost: c ?? it.cost ?? null, off: false });
  // the helper's prices per purchase (a tile built to level 3 is three checked steps of one purchase)
  const priced = ok ? costsByItem(ok.steps, req.buys.length) : [];
  const shown = req.buys.map((it, i) => ({ it, x: line(it, priced[i], it.kind) }))
    .filter((s) => s.it.kind !== 'move').map((s) => s.x);
  const total = ok ? ok.cost : Object.keys(ask.cost).length ? ask.cost : sumCost(ask.items);
  const moved = new Set(ask.moves.map((m) => m.id)).size;

  return (
    <div ref={box} class="confirm buy-sheet" role="dialog" aria-labelledby="buy-sheet-h">
      <button type="button" class="icon-btn buy-sheet-x" aria-label="Close" onClick={onClose}><UIIcon name="close" /></button>
      {control === 'no-helper' ? (
        <div class="gc-info">
          <h3 id="buy-sheet-h">Buy it from here</h3>
          <p>The free helper on your game PC buys what this list recommends with your own resources, in the order shown, after a full backup of your save.</p>
          <p><a class="btn btn-primary" href={HELPER_EXE_URL} download="ballxpit-helper.exe" onClick={() => { if (!demo.value) setPlayMode('auto'); }}>
            <UIIcon name="download" /> Download the helper (.exe, Windows)</a></p>
          <HelperSteps />
          <p class="hint">Already have it? <a href="#/start" onClick={(e) => { e.preventDefault(); onClose(); toConnect(); }}>Connect it</a>.</p>
        </div>
      ) : control === 'not-offered' ? (
        <div class="gc-info">
          <h3 id="buy-sheet-h">Buy it from here</h3>
          <p class="hn-why">This helper cannot buy yet: it needs a newer helper. Update it from its window (or download the newest), then press again.</p>
          <p><a class="btn" href={HELPER_EXE_URL} download="ballxpit-helper.exe"><UIIcon name="download" /> Download the newest helper</a></p>
        </div>
      ) : jobId ? (
        <>
          {tracked?.job ? <HarvestJob h={h} job={tracked.job} loaded={!!tracked.loaded} title="Buying" />
            : <p class="muted" role="status">Handing the purchases to the helper…</p>}
        </>
      ) : (
        <>
          <h3 id="buy-sheet-h">{ask.title}</h3>
          <p class="buy-sheet-lead"><b>{buyHeading(ask.items)}:</b></p>
          <ol class="buy-sheet-list">
            {shown.map((x, i) => <li key={i} class={x.off ? 'is-down' : undefined}><span>{x.text}</span><span class="buy-cost">{x.cost ? netText(x.cost) : ''}</span></li>)}
          </ol>
          <p class="buy-sheet-total">Costs <b>{netText(total)}</b>{moved ? <span class="muted"> · moves {moved} building{moved === 1 ? '' : 's'} to make room</span> : null}</p>
          {ask.relaid.length ? <p class="muted">Also moves {ask.relaid.length} building{ask.relaid.length === 1 ? '' : 's'} into the layout these gains were measured on.</p> : null}
          {ask.note ? <p class="muted">{ask.note}</p> : null}
          {ok ? <p class="hint">Checked on your save: you have {stockText(ok.stock_before)}; after it, {stockText(ok.stock_after)}.</p>
            : check && !check.ok ? <p class="hn-why" role="alert">The helper will not buy this: {check.refused}</p>
              : checkErr ? <p class="hn-why" role="alert">The helper could not check it: {checkErr}</p>
                : <p class="muted" role="status">The helper is checking your save…</p>}
          <p class="hint">{h?.mock ? 'This is the demo: the simulated helper plays the purchases through; nothing is bought and no game is touched.'
            : 'The helper backs up your save, then makes these purchases in this order. Leave the mouse alone until it is done.'}</p>
          <div class="row">
            <button type="button" class="btn btn-primary" disabled={!ok || starting} onClick={start}>{starting ? 'Starting…' : shown.length === 1 ? 'Yes, buy it' : `Yes, buy all ${shown.length}`}</button>
            <button type="button" class="btn" onClick={onClose}>Not now</button>
          </div>
        </>
      )}
      {error ? <p class="error" role="alert">{error}</p> : null}
    </div>
  );
}
