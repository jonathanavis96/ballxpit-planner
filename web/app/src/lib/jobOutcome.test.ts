// The Apply sheet's message for a failed helper job says whether the save was changed: a restore that put the
// backup back and then failed at the relaunch, or failed part way through its files, did change it.
import { describe, expect, it } from 'vitest';
import type { Job } from '../helper/client';
import { failureNote } from './jobOutcome';

const job = (kind: Job['kind'], result: Job['result']): Job => ({ id: 'j', kind, status: 'failed', steps: [], log: [], result });

describe('failureNote', () => {
  it('a restore that put the backup back and then failed at the main menu does not say nothing was written', () => {
    const n = failureNote(job('restore', { restored: 'B1', save_changed: true, pre_restore_backup: 'B2-pre-restore' }));
    expect(n).not.toMatch(/Nothing was written/);
    expect(n).toMatch(/Backup B1 was already put back/);
    expect(n).toMatch(/B2-pre-restore/);
  });

  it('a restore that failed part way says the save is mixed', () => {
    const n = failureNote(job('restore', { save_changed: true, restored_files: ['meta1.yankai'], pre_restore_backup: 'B2-pre-restore' }));
    expect(n).toMatch(/replaced part of the save \(meta1\.yankai\)/);
  });

  it('a helper without save_changed: restored or written still counts as changed', () => {
    expect(failureNote(job('restore', { restored: 'B1' }))).toMatch(/already put back/);
    expect(failureNote(job('apply', { written: true }))).toMatch(/already written/);
  });

  it('nothing replaced: the save is as it was', () => {
    expect(failureNote(job('restore', { pre_restore_backup: 'B2-pre-restore', save_changed: false }))).toBe('Nothing was written: your save is as it was.');
    expect(failureNote(job('apply', { backup: 'B1' }))).toBe('Nothing was written: your save is as it was.');
    expect(failureNote(job('apply', undefined))).toBe('Nothing was written: your save is as it was.');
  });
});
