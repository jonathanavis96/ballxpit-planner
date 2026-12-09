// A helper error in plain words (4 Dec: "every helper error on the site in plain words"): one line saying what
// happened, what it means for the game and what to do, with the helper's own words kept for "More info".
import type { Job } from '../helper/client';
import { stepWords } from './jobWords';
import { HELPER_ANTIVIRUS_URL } from './links';

export interface PlainError {
  /** what happened, in plain words */
  what: string;
  /** what it means for the player's game (empty when nothing is known about it) */
  means: string;
  /** what to do now */
  todo: string;
  /** the one line: what, means and todo together */
  line: string;
  /** the helper's own words, for More info */
  technical: string;
  /** a help page, linked after the line */
  help?: string;
}

const RETRY = 'Try again; if it stops again, press Report a bug.';

// [pattern on the helper's own words, what happened, what to do] — the first match wins
const KNOWN: [RegExp, string, string][] = [
  [/someone moved the mouse|moved the mouse|someone used the (?:mouse|PC)|UserActive|input that is not its own|AimStop|AimPressed|hover stopped/i,
    'The mouse or keyboard was used while the helper was working', 'Leave the mouse and keyboard alone until it finishes, then try again.'],
  [/not in front|GameNotFront|another window/i, 'The game window was not in front', 'Bring the game to the front, then try again.'],
  [/Harvest button is dimmed|no harvest is available/i, 'No harvest is ready in the game yet', 'Wait until the Harvest button lights up, then try again.'],
  // before the main menu: the helper's words for a screen it does not know name the main menu too
  [/screen this step does not know|unknown screen|not one the pause-menu step knows|Build menu did not close/i,
    'The game showed a screen the helper does not recognise',
    'If a game menu is open, close it (its X button), then try again with the game in front.'],
  [/main menu is showing|screen reads 'menu'/i, 'The game was at its main menu', 'Press Continue in the game, then try again.'],
  [/dialog is open|Cool button/i, 'A message was open in the game', 'Close it in the game, then try again.'],
  [/preview dots|preview check|preview line/i, 'The helper could not check the aim line on the screen', RETRY],
  [/camera model|camera moved|view is not one|pit's rim|zoomed in too far/i, 'The helper did not recognise the game\'s camera view', RETRY],
  [/memory could not be read|read from the game's memory|CurState/i, 'The game was not where the helper expected it', RETRY],
  [/Balls is not running|game is not running|did not start|could not start/i, 'The game was not running', 'Start the game, then try again.'],
  [/Steam|Auto-Cloud|cloud cache/i, 'Steam\'s cloud save did not match the save on the PC', 'Let Steam finish syncing, then try again.'],
  [/back ?up|hashes/i, 'The helper could not back up your save safely', RETRY],
  [/did not answer|timed out|timeout|not reachable|Failed to fetch|NetworkError/i, 'The helper on the game PC did not answer in time', 'Check the helper is running on the game PC, then try again.'],
  [/refuse|SaveError/i, 'The helper refused this layout for your save', 'Look at the reason under More info; change the layout or try another.'],
];

function known(detail: string): { what: string; todo: string } | null {
  for (const [re, what, todo] of KNOWN) if (re.test(detail)) return { what, todo };
  return null;
}

/** What a failed job did to the game, in one short sentence (lib/jobOutcome.ts says it at length). */
export function jobMeans(job: Job): string {
  const r = job.result ?? {};
  const harvest = job.kind === 'harvest' || job.kind === 'now';
  if (harvest && job.steps.some((s) => s.name === 'launch' && s.ok === true)) return 'The harvest already ran in the game.';
  const changed = r.save_changed ?? (!!r.written || !!r.restored);
  if (!changed) {
    if (job.kind === 'now' && job.steps.some((s) => s.name === 'quit the game' && s.ok === true && s.detail !== 'not running')) {
      return 'Nothing was changed; the game saved and closed, so start it again.';
    }
    return harvest ? 'Nothing was changed or launched: your save is as it was.' : 'Nothing was changed: your save is as it was.';
  }
  if (harvest) return 'The new layout is in your save but nothing was launched (Restore puts the old one back).';
  if (job.kind === 'restore') return r.restored ? `Your save is now backup ${r.restored}.` : 'The restore stopped part way: run Restore again.';
  return 'The new save was written (Restore puts the old one back).';
}

function join(what: string, means: string, todo: string): string {
  return [what.replace(/[.\s]+$/, '') + '.', means, todo].filter(Boolean).join(' ');
}

/** A failed job in plain words; null when it did not fail. */
export function jobError(job: Job): PlainError | null {
  if (job.status !== 'failed') return null;
  const step = job.steps.find((s) => s.ok === false);
  const detail = step?.detail ?? '';
  const technical = step ? `${step.name}: ${detail}` : (job.log?.slice(-1)[0] ?? 'no step failed');
  const launched = job.steps.some((s) => s.name === 'launch' && s.ok === true);
  // the helper's own plain words (9 Dec) say what happened and what to do; what the job had already done to
  // the game (a launch, a layout written) is still said after them, as for any other failure
  if (step?.plain) {
    const m = jobMeans(job);
    const means = /^Nothing was changed/.test(m) ? '' : m;
    const todo = launched ? 'Check the game; nothing is tried again on its own.' : '';
    return { what: step.plain, means, todo, line: join(step.plain, means, todo), technical };
  }
  const k = known(detail);
  const what = k?.what ?? `The helper stopped at “${stepWords(step?.name ?? 'a step')}”`;
  const todo = launched ? 'Check the game; nothing is tried again on its own.' : k?.todo ?? RETRY;
  const means = jobMeans(job);
  return {
    what, means, todo, line: join(what, means, todo), technical,
  };
}

/** Any other helper error (a request the helper refused or did not answer) in plain words. */
export function helperError(message: string): PlainError {
  // the helper stopped answering in the middle of a job: seen from an antivirus stopping the .exe (Bitdefender, 8 Dec)
  if (/^Lost touch with the helper[^:]*: The helper is not answering/.test(message)) {
    const what = 'Lost touch with the helper';
    const todo = 'Your antivirus may have stopped it: allow ballxpit-helper.exe in it, then start the helper again.';
    return { what, means: '', todo, line: join(what, '', todo), technical: message, help: HELPER_ANTIVIRUS_URL };
  }
  const k = known(message);
  const what = k?.what ?? 'The helper could not do that';
  const todo = k?.todo ?? RETRY;
  return { what, means: '', todo, line: join(what, '', todo), technical: message };
}

/** The game reader's line (the screen agent did not start: an antivirus, usually), or null. On a job that failed it is an
 *  alert beside the error; on one that worked it is only a note: the job did its work without the reader (no memory
 *  reads, no exact aim), and nothing needs doing before the next one (a player's job, 8 December: an alert under a
 *  harvest that had gone well). */
export function gameReaderNote(job: Job): { line: string; alert: boolean } | null {
  const said = job.result?.game_reader;
  if (!said || job.status === 'running') return null;
  const line = said.replace(/[.\s]+$/, '') + '.';
  if (job.status === 'failed') return { line, alert: true };
  return { line: `It worked without the helper's game reader, which reads the game for an exact aim. ${line}`, alert: false };
}
