// Buying what Buy next recommends through the helper on the game PC (asked 4 Dec 2026): the sheet a Buy, Upgrade or
// Buy all press opens. As the top bar's game controls (components/GameControls): without a connected helper it shows
// how to get one, a helper that cannot buy says it needs a newer one, and a real press first shows the exact list and
// what it costs, as the helper's own check of the save finds it (POST /api/buy/check), then asks. Once confirmed the
// job's steps show here and in the top bar's panel (state.trackJob, components/HarvestJob).
import { useEffect, useRef, useState } from 'preact/hooks';
import type { Move } from '../engine/engine-types';
import { HelperError, type BuyCheck, type Helper, type HelperStatus } from '../helper/client';
import { costsByItem, netText, sumCost, type Rm } from '../lib/autobuy';
import { basketRequest, stepLines, type BasketEntry } from '../lib/basket';
import { RES, RES_NAME } from '../lib/appdata';
import { num } from '../lib/format';
import { helperError } from '../lib/jobError';
import { HELPER_EXE_URL } from '../lib/links';
import { demo, helperJob, map, setPlayMode, trackJob } from '../state';
import { ErrorLine } from './ErrorLine';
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

/** What the sheet asks to buy: the basket's entries in order (lib/basket), the re-laid town's moves, where a building
 *  stands (to name a take-down without the map). */
export interface BuyAsk { entries: BasketEntry[];
  /** the re-laid town's moves Buy next measured on (lib/autobuy relaidMoves): sent first */
  relaid: Move[];
  at: (id: number) => [number, number] | undefined }

const stockText = (c: Rm) => RES.map((r) => `${num(Math.floor(c[r] ?? 0))} ${RES_NAME[r]}`).join(', ');

export function BuySheet({ h, control, ask: live, clash, auto = false, onRemove, onStarted, onClose }: { h: Helper | null; control: BuyControl; ask: BuyAsk;
  /** Buy by itself opened it: it confirms on its own once the helper's check passes (never on a refusal or a clash) */
  auto?: boolean;
  /** why the basket cannot be bought as it is (lib/basket basketClash), or null */
  clash: string | null;
  /** take one entry out of the basket */
  onRemove: (key: string) => void;
  /** the helper took the job: the basket is spent (this sheet keeps showing the job) */
  onStarted: () => void;
  onClose: () => void }) {
  const [check, setCheck] = useState<BuyCheck | null>(null);
  const [checkErr, setCheckErr] = useState<string | null>(null);
  const [starting, setStarting] = useState(false);
  // on a narrow screen the basket is a drawer that starts folded to its foot (the cost and the answer), so the rows above
  // it stay in view; it unfolds on a press, or by itself when there is a refusal to read
  const [unfolded, setUnfolded] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [jobId, setJobId] = useState<string | null>(null);
  // the basket as it was when Yes was pressed: the job's sheet keeps it while the page empties the basket
  const [sent, setSent] = useState<BuyAsk | null>(null);
  const ask = sent ?? live;
  const req = basketRequest(ask.entries, ask.relaid);
  const reqKey = JSON.stringify(req);
  // the helper's own check of the whole basket, in order, on the save on disk (the save can lag the game): what the
  // sheet shows and asks. A basket the page already knows clashes is not sent.
  useEffect(() => {
    setCheck(null); setCheckErr(null);
    if (control !== 'ready' || !h?.buyCheck || jobId || clash || !req.buys.length) return;
    let live = true;
    h.buyCheck(req).then((c) => { if (live) setCheck(c); }, (e) => { if (live) setCheckErr((e as Error).message); });
    return () => { live = false; };
  }, [h, control, reqKey, clash]);
  // docked at the foot of the window (styles .buy-sheet), so always in view: never scrolled to (5 Dec, a press must not
  // move the page); closed with Escape too
  const box = useRef<HTMLDivElement>(null);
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
    setStarting(false); setSent(live); setJobId(id); onStarted();
    trackJob(h, id).catch((e) => setError(`Lost touch with the helper: ${(e as Error).message} The purchases may still be running; the top bar follows them.`));
  };

  const ok = check?.ok && !clash ? check : null;
  // Buy by itself: the press of Yes, once, when the check passed
  const autoSent = useRef(false);
  useEffect(() => {
    if (!auto || !ok || starting || jobId || error || autoSent.current) return;
    autoSent.current = true;
    void start();
  }, [auto, ok, starting, jobId, error]);
  // the helper's prices per purchase (a tile built to level 3 is three checked steps of one purchase); places in words
  const priced = ok ? costsByItem(ok.steps, req.buys.length) : [];
  const shown = stepLines(req.buys, priced, map.value, ask.at);
  const total = ok ? ok.cost : sumCost(ask.entries.map((e) => ({ cost: e.cost })));
  const moved = new Set(ask.entries.flatMap((e) => e.moves.map((m) => m.id))).size;
  const notes = ask.entries.map((e) => e.note).filter(Boolean);
  const many = ask.entries.length > 1;
  const why = !ok && (clash || (check && !check.ok) || checkErr);
  const open = unfolded || !!why || !!jobId || control !== 'ready';

  return (
    <div ref={box} class={`confirm buy-sheet${open ? ' is-open' : ''}`} role="dialog" aria-labelledby="buy-sheet-h">
      {control === 'no-helper' ? (
        <div class="gc-info">
          <button type="button" class="icon-btn buy-sheet-x" aria-label="Close" onClick={onClose}><UIIcon name="close" /></button>
          <h3 id="buy-sheet-h">Buy it from here</h3>
          <p>The free helper on your game PC buys what this list recommends with your own resources, in the order shown, after a full backup of your save.</p>
          <p><a class="btn btn-primary" data-track="download_helper" href={HELPER_EXE_URL} download="ballxpit-helper.exe" onClick={() => { if (!demo.value) setPlayMode('auto'); }}>
            <UIIcon name="download" /> Download the helper (.exe, Windows)</a></p>
          <HelperSteps />
          <p class="hint">Already have it? <a href="#/start" onClick={(e) => { e.preventDefault(); onClose(); toConnect(); }}>Connect it</a>.</p>
        </div>
      ) : control === 'not-offered' ? (
        <div class="gc-info">
          <button type="button" class="icon-btn buy-sheet-x" aria-label="Close" onClick={onClose}><UIIcon name="close" /></button>
          <h3 id="buy-sheet-h">Buy it from here</h3>
          <p class="hn-why">This helper cannot buy yet: it needs a newer helper. Update it from its window (or download the newest), then press again.</p>
          <p><a class="btn" href={HELPER_EXE_URL} download="ballxpit-helper.exe"><UIIcon name="download" /> Download the newest helper</a></p>
        </div>
      ) : jobId ? (
        <>
          <button type="button" class="icon-btn buy-sheet-x" aria-label="Close" onClick={onClose}><UIIcon name="close" /></button>
          <div class="buy-sheet-body buy-sheet-job">
            {tracked?.job ? <HarvestJob h={h} job={tracked.job} loaded={!!tracked.loaded} title="Buying" />
              : <p class="muted" role="status">Handing the purchases to the helper…</p>}
          </div>
        </>
      ) : (
        <>
          {/* a shopping-cart panel (5 Dec): docked on the right beside the list (a drawer at the foot of a narrow
              screen), what is in it at the top, the steps scrolling on their own, the cost and the answer at its foot */}
          <div class="buy-sheet-top">
            <button type="button" class="icon-btn buy-sheet-x" aria-label="Close" onClick={onClose}><UIIcon name="close" /></button>
            {many ? (
              <>
                <h3 id="buy-sheet-h">Basket <span class="buy-all-n">{ask.entries.length}</span></h3>
                <ul class="buy-sheet-entries">
                  {ask.entries.map((e) => (
                    <li key={e.key}><span>{e.title}</span>
                      <button type="button" class="icon-btn buy-sheet-rm" aria-label={`Take “${e.title}” out`} title="Take it out" onClick={() => onRemove(e.key)}><UIIcon name="close" /></button></li>
                  ))}
                </ul>
              </>
            ) : <h3 id="buy-sheet-h">{ask.entries[0]?.title}</h3>}
            {ok ? (
              <p class="buy-sheet-stock"><span>Before: {stockText(ok.stock_before)}</span><span>After: {stockText(ok.stock_after)}</span></p>
            ) : clash ? <p class="hn-why" role="alert">{clash}</p>
              : check && !check.ok ? <p class="hn-why" role="alert">The helper will not buy this: {check.refused}</p>
                : checkErr ? <p class="hn-why" role="alert">The helper could not check it: {checkErr}</p>
                  : <p class="muted buy-sheet-stock" role="status">Checking your save…</p>}
          </div>
          <div class="buy-sheet-body">
            <ol class="buy-sheet-list">
              {shown.map((x, i) => <li key={i} class={x.off ? 'is-down' : undefined}><span>{x.text}</span><span class="buy-cost">{x.cost ? netText(x.cost) : ''}</span></li>)}
            </ol>
            {moved || ask.relaid.length || notes.length ? (
              <p class="muted buy-sheet-notes">{[moved ? `Moves ${moved} building${moved === 1 ? '' : 's'} to make room.` : '',
                ask.relaid.length ? `Also moves ${ask.relaid.length} building${ask.relaid.length === 1 ? '' : 's'} into the layout these gains were measured on.` : '',
                ...notes].filter(Boolean).join(' ')}</p>
            ) : null}
            {h?.mock ? <p class="hint">This is the demo: the simulated helper plays the purchases through; nothing is bought and no game is touched.</p> : null}
          </div>
          <div class="buy-sheet-foot">
            <p class="buy-sheet-total">Costs <b>{netText(total)}</b></p>
            <div class="buy-sheet-acts">
              <button type="button" class="btn btn-primary" disabled={!ok || starting} onClick={start}>{starting ? 'Starting…' : shown.length === 1 ? 'Yes, buy it' : `Yes, buy all ${shown.length}`}</button>
              <button type="button" class="btn" onClick={onClose}>Not now</button>
              <button type="button" class="btn buy-sheet-fold" aria-expanded={open} onClick={() => setUnfolded(!unfolded)}>
                {open ? 'Fold ▾' : `${shown.length} step${shown.length === 1 ? '' : 's'} ▴`}</button>
            </div>
          </div>
        </>
      )}
      {error ? (helperError(error).help ? <ErrorLine h={h} message={error} /> : <p class="error buy-sheet-err" role="alert">{error}</p>) : null}
    </div>
  );
}
