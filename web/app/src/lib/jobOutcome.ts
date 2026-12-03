// What a failed helper job did to the save, in the words the Apply sheet shows. A restore that put the backup back
// and then failed at the relaunch has changed the save as surely as a layout write has.
import type { Job } from '../helper/client';

export function failureNote(job: Job): string {
  const r = job.result ?? {};
  const changed = r.save_changed ?? (!!r.written || !!r.restored);
  if ((job.kind === 'harvest' || job.kind === 'now') && job.steps.some((s) => s.name === 'launch' && s.ok === true)) {
    return 'The harvest was already launched when this step failed, so it happened in the game: check the game. '
      + 'The forecast against what came back may be missing below. Nothing is tried again on its own.';
  }
  if (!changed) {
    // a new layout run saves the game through its pause menu and closes it first: the save is then the game's own
    const closed = job.kind === 'now' && job.steps.some((s) => s.name === 'quit the game' && s.ok === true && s.detail !== 'not running');
    if (closed) return 'Nothing was written and nothing was launched. The game saved through its pause menu and closed '
      + 'before this step, so your save is the game\'s own from then: start the game again to carry on. Nothing is tried again on its own.';
    return job.kind === 'harvest' || job.kind === 'now'
      ? 'Nothing was written and nothing was launched: your save is as it was. Nothing is tried again on its own.'
      : 'Nothing was written: your save is as it was.';
  }
  if (job.kind === 'harvest' || job.kind === 'now') {
    return 'The new layout and launch were already written when this step failed, and nothing was launched. Check the '
      + 'game; Restore below puts the backup back. Nothing is tried again on its own.';
  }
  if (job.kind === 'restore') {
    const before = r.pre_restore_backup ? ` The save from before the restore is in backup ${r.pre_restore_backup}.` : '';
    if (r.restored) return `Backup ${r.restored} was already put back when this step failed: your save is now that backup. Check the game.${before}`;
    const files = r.restored_files?.length ? ` (${r.restored_files.join(', ')})` : '';
    return `The restore replaced part of the save${files} before it failed, so the save is a mix of old and new files: run Restore again.${before}`;
  }
  return 'The new save was already written when this step failed. Check the game; Restore below puts the backup back.';
}
