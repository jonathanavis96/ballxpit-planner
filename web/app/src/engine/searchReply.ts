// One search's answer as local.ts takes it, from engine-rs's search result (the same JSON from the WebAssembly search in
// a Web Worker and from the helper's native `bxp web-search`, engine-rs engine/src/websearch.rs).
import { staffPlanOf } from './types';

// eslint-disable-next-line @typescript-eslint/no-explicit-any
export function searchReplyOf(r: any) {
  return { layout: r.layout, planned: r.planned, total: r.score.total, iters: r.iters, movesPerSec: r.movesPerSec,
    launch: r.launch, launchExact: r.launchExact, aim: r.aim, staff: r.staff, ...staffPlanOf(r), rank: r.rank, origin: r.seedOrigin, leaves: r.leaves, faults: r.faults?.text, nextMean: r.nextMean ?? undefined,
    inside: r.enclosedRule?.on ? (r.enclosedRule.inside ?? 0) : 0,
    // THE RING RULE FIRST (ringzero): its ring count, ranked before the value in the pick (engine-rs keep::PickRow ring)
    ring: r.ringRule?.on ? (r.ringRule.violations ?? 0) : 0,
    handover: r.handover ?? undefined, aborted: false };
}
