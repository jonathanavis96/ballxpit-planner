// A helper job's steps in plain words (the ids are helper/jobs.py's, helper/harvest.py's and helper/now.py's), the step
// that comes next, and about how long the job takes.
import type { HelperStatus, Job } from '../helper/client';

const WORDS: Record<string, string> = {
  'read the save': 'Reading your save',
  'harvest ready': 'Checking the harvest is ready',
  'game window': 'Finding the game',
  'game running': 'Checking the game',
  'save and quit': 'Saving and closing the game',
  'quit the game': 'Closing the game',
  'copy the save': 'Copying your save',
  search: 'Finding a better layout',
  plan: 'Checking the new layout',
  'Steam Auto-Cloud in sync': 'Waiting for Steam to sync',
  'cloud check and backup': 'Backing up your save',
  'back up the save folder': 'Backing up your save',
  'check the backup': 'Checking the backup',
  'build the new save': 'Preparing the layout',
  're-check before replacing': 'Checking nothing changed',
  'write the save': 'Writing the layout',
  'write the launch': 'Writing the launch',
  'purchases in the game': 'Checking the game holds your purchases',
  restore: 'Putting the backup back',
  'launch the game': 'Starting the game',
  'main menu': 'Waiting for the main menu',
  'click Continue': 'Opening your town',
  'town loaded': 'Checking your town',
  'town matches the plan': 'Checking the layout',
  'harvest mode': 'Opening the harvest',
  camera: 'Lining up the view',
  'worker order': 'Checking the workers',
  'move the launcher': 'Moving to the launch spot',
  aim: 'Aiming',
  'aim preview': 'Checking the aim',
  'dry run': 'Aimed, not launched',
  launch: 'Launching',
  summary: 'Harvesting',
  'save after the harvest': 'Reading what came in',
};
/** A step's words; an id this page does not know (a newer helper's) is shown as it is, never as a number. */
export function stepWords(name: string): string {
  return WORDS[name] ?? (name ? name.charAt(0).toUpperCase() + name.slice(1) : 'Working');
}

// the order the steps finish in; a job leaves out what it does not need
const HARVEST = ['read the save', 'harvest ready', 'quit the game', 'Steam Auto-Cloud in sync', 'back up the save folder', 'build the new save',
  're-check before replacing', 'write the save', 'launch the game', 'main menu', 'click Continue', 'town loaded', 'harvest mode', 'camera',
  'worker order', 'aim', 'launch', 'summary', 'save after the harvest'];
const ORDER: Record<Job['kind'], string[]> = {
  harvest: HARVEST,
  now: ['harvest ready', 'game window', 'save and quit', 'copy the save', 'search', 'plan', ...HARVEST.slice(3)],
  apply: ['quit the game', 'Steam Auto-Cloud in sync', 'back up the save folder', 'build the new save', 're-check before replacing', 'write the save', 'launch the game', 'main menu', 'click Continue', 'town loaded'],
  restore: ['quit the game', 'check the backup', 'back up the save folder', 'restore', 'launch the game', 'main menu', 'click Continue', 'town loaded'],
  // helper/jobs.py run_apply with purchases (start_buy): the apply steps, then the memory check of what was bought
  buy: ['quit the game', 'Steam Auto-Cloud in sync', 'back up the save folder', 'build the new save', 're-check before replacing', 'write the save', 'launch the game', 'main menu', 'click Continue', 'town loaded', 'purchases in the game'],
};

/** What a running job is doing now: the first step of its order after the last one it finished. */
export function currentWords(job: Pick<Job, 'kind' | 'steps'>): string {
  const last = [...job.steps].reverse().find((s) => s.ok === true)?.name;
  const order = ORDER[job.kind] ?? [];
  if (!last) return stepWords(order[0] ?? '');
  const i = order.indexOf(last);
  return i < 0 ? 'Working' : i + 1 < order.length ? stepWords(order[i + 1]) : 'Finishing';
}

// ---- the run, as a player would tell it. The same list as the helper's own (helper/steps.py, docs/contracts.md), which
// the overlay on the game PC shows: a helper from v0.2.12 sends it with the job (plan, now); for an older one the page
// works it out from the steps the job finished.

export type Art = 'search' | 'presearch' | 'wait' | 'save' | 'close' | 'backup' | 'layout' | 'position' | 'restore' | 'start' | 'load' | 'view' | 'aim' | 'launch' | 'harvest' | 'read' | 'buy';
export interface Stage { id: string; title: string; secs: number; state: 'done' | 'now' | 'wait' | 'failed' }
/** id: what the player reads, usual seconds (medians of 51 full runs, 2-3 December). */
const STEPS: Record<Art, [string, number]> = {
  search: ['Searching for a better layout', 120], presearch: ['Searching for a better layout while you play', 120],
  wait: ['Waiting until the harvest is due', 300], save: ['Saving your game', 9], close: ['Closing the game', 1],
  backup: ['Backing up your save', 2], layout: ["Re-arranging your town's layout", 1], position: ['Moving your character into position', 1],
  restore: ['Putting your old save back', 2], start: ['Starting the game', 16], load: ['Loading your town', 3], view: ['Lining up the view', 14],
  aim: ['Aiming', 3], launch: ['Launching', 2], harvest: ['Harvesting', 25], read: ['Reading what came in', 6],
  buy: ['Buying and building', 2],
};
const PLANS: Record<Job['kind'], Art[]> = {
  harvest: ['save', 'close', 'backup', 'layout', 'position', 'start', 'load', 'view', 'aim', 'launch', 'harvest', 'read'],
  now: ['save', 'close', 'search', 'backup', 'layout', 'position', 'start', 'load', 'view', 'aim', 'launch', 'harvest', 'read'],
  apply: ['save', 'close', 'backup', 'layout', 'start', 'load'],
  restore: ['close', 'backup', 'restore', 'start', 'load'],
  buy: ['save', 'close', 'backup', 'buy', 'start', 'load'],
};
/** A finished step of the helper's -> the stage it belongs to. */
const STAGE_OF: Record<string, Art> = {
  'read the save': 'save', 'harvest ready': 'save', 'game window': 'save', 'game running': 'save', 'save and quit': 'close', 'quit the game': 'close', 'copy the save': 'close',
  search: 'search', plan: 'search',
  'Steam Auto-Cloud in sync': 'backup', 'cloud check and backup': 'backup', 'back up the save folder': 'backup', 'check the backup': 'backup',
  'build the new save': 'layout', 're-check before replacing': 'layout', 'write the save': 'position', 'write the launch': 'position', restore: 'restore',
  'launch the game': 'start', 'main menu': 'start', 'click Continue': 'load', 'town loaded': 'load', 'town matches the plan': 'load',
  'harvest mode': 'view', camera: 'view', 'worker order': 'view', 'move the launcher': 'view', aim: 'aim', 'aim preview': 'aim', 'dry run': 'aim',
  launch: 'launch', summary: 'harvest', 'save after the harvest': 'read',
};
/** The last step of each stage: once it is done, the next stage has begun. */
const ENDS = new Set(['read the save', 'save and quit', 'quit the game', 'copy the save', 'plan', 'back up the save folder', 'cloud check and backup', 're-check before replacing',
  'write the save', 'write the launch', 'purchases in the game', 'restore', 'main menu', 'town loaded', 'town matches the plan', 'worker order', 'aim', 'aim preview', 'launch', 'summary', 'save after the harvest']);

/** A buy job (helper/jobs.py start_buy) reports the apply steps: building and writing the save is its buying stage, and
 *  its last step, the memory check, belongs to loading the town. */
const STAGE_OF_BUY: Record<string, Art> = {
  'build the new save': 'buy', 're-check before replacing': 'buy', 'write the save': 'buy', 'purchases in the game': 'load',
};

type JobLike = Pick<Job, 'kind' | 'status' | 'steps'> & Partial<Pick<Job, 'plan' | 'now'>>;

/** The stages of a job and where it is. A stage it passed without a step of its own counts as done. */
export function stagesOf(job: JobLike): Stage[] {
  const plan = job.plan?.length ? job.plan : (PLANS[job.kind] ?? []).map((id) => ({ id: id as string, text: STEPS[id][0], secs: STEPS[id][1] }));
  const at = (id: string | undefined) => plan.findIndex((p) => p.id === id);
  const stage = (name: string): Art | undefined => (job.kind === 'buy' ? STAGE_OF_BUY[name] : undefined) ?? STAGE_OF[name];
  let now = plan.length;
  if (job.status !== 'done') {
    const failed = job.steps.find((s) => s.ok === false);
    const done = job.steps.filter((s) => s.ok === true && at(stage(s.name)) >= 0);
    const last = done.reduce((m, s) => Math.max(m, at(stage(s.name)) + (ENDS.has(s.name) ? 1 : 0)), 0);
    now = Math.min(plan.length - 1, job.now && at(job.now.id) >= 0 ? at(job.now.id)
      : failed && at(stage(failed.name)) >= 0 ? at(stage(failed.name)) : last);
  }
  return plan.map((p, i) => ({ id: p.id, title: p.text, secs: p.secs, state: i < now ? 'done' : i > now ? 'wait' : job.status === 'failed' ? 'failed' : 'now' }));
}

/** Seconds left of a running job: the helper's own figure, else the stages still to come (the one under way counted
 *  from when the last step ended, `ran` seconds into the job). */
export function secondsLeft(job: JobLike, ran: number): number {
  if (job.now?.left != null) return job.now.left;
  const st = stagesOf(job), i = st.findIndex((s) => s.state === 'now');
  if (i < 0) return 0;
  const began = [...job.steps].reverse().find((s) => s.ok === true && s.at != null)?.at ?? 0;
  return Math.max(0, st[i].secs - Math.max(0, ran - began)) + st.slice(i + 1).reduce((a, s) => a + s.secs, 0);
}

/** The hands-off line's count, live to the second: "~45 s", "~2 min 10 s" (asked 4 Dec 2026: "for ~N s", with the time left). */
export function handsOffFor(s: number): string {
  const n = Math.max(1, Math.ceil(s));
  if (n < 90) return `~${n} s`;
  const m = Math.floor(n / 60), r = n % 60;
  return r ? `~${m} min ${r} s` : `~${m} min`;
}

/** "about 40 seconds", "about 2 minutes". */
export function aboutTime(s: number): string {
  if (s < 75) return `about ${Math.max(5, s < 20 ? Math.ceil(s / 5) * 5 : Math.ceil(s / 10) * 10)} seconds`;
  const m = Math.round(s / 60);
  return `about ${m} minute${m === 1 ? '' : 's'}`;
}

/** How the player will see on the game's own screen that a run has finished: only what this helper says it does. The
 *  game is left running in its town at the end, never paused (4 Dec): a paused game's clock stands still. */
export function doneSign(job: Pick<Job, 'kind' | 'plan'>, s: Pick<HelperStatus, 'overlay' | 'controls'> | null, _autoOn: boolean): string | null {
  return job.plan?.length && s?.overlay === true ? 'When it has finished, the box on your game screen turns green.' : null;
}
