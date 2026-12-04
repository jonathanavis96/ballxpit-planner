// The demo helper's purchases (helper/client.ts mockHelper): its check of a purchase list against the town's stock as
// the page has it, and the steps its job plays through. Nothing is bought; no game is touched.
import type { BuyRequest } from './autobuy';
import { itemText, pays, subCost, sumCost, type Rm } from './autobuy';
import type { BuyCheck, BuyCheckStep } from '../helper/client';

let stock: Rm = {};
/** The stock the demo helper checks against: the town's, as Buy next has it (set by the panel). */
export function setDemoStock(s: Rm) { stock = { ...s }; }
export const mockStock = (): Rm => ({ ...stock });

export function buyCheckOf(req: BuyRequest, have: Rm): BuyCheck {
  if (!req.buys.length) return { ok: false, refused: 'nothing to buy' };
  let left = { ...have };
  const steps: BuyCheckStep[] = [];
  for (const it of req.buys) {
    if (!pays(left, it.cost ?? {})) return { ok: false, refused: `the save does not have enough for “${itemText(it)}”` };
    left = subCost(left, it.cost ?? {});
    steps.push({ ...it, cost: it.cost ?? {}, stock_after: { ...left }, item: steps.length + 1 });
  }
  return { ok: true, steps, cost: sumCost(req.buys), stock_before: { ...have }, stock_after: left };
}

const buys = (req: BuyRequest) => req.buys.filter((i) => i.kind !== 'move');
const moves = (req: BuyRequest) => req.buys.length - buys(req).length;

/** The demo job's steps: the same names the helper's buy job reports. */
export function BUY_STEPS(req: BuyRequest): string[][] {
  const what = buys(req).map((it) => itemText(it)).join('; ') + (moves(req) ? `; ${moves(req)} buildings moved` : '');
  return [
    ['save through the pause menu', 'saved by the game'], ['quit the game', 'Balls.exe closed'],
    ['Steam Auto-Cloud in sync', 'the cloud holds this save'], ['back up the save folder', 'the save as it was, 3 files'],
    ['build the new save', `bought: ${what}; verified by tools/save_buy.py`], ['re-check before replacing', 'nothing changed'],
    ['write the save', 'written'], ['launch the game', 'Balls.exe started'], ['main menu', 'the menu is up'],
    ['click Continue', 'clicked'], ['town loaded', 'the town shows'],
    ['purchases in the game', "the game's memory holds every building as written"],
  ];
}
