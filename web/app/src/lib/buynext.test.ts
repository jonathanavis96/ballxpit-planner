// The Buy next panel's request to the engine carries the Upgrades sheet's "Gold per run" (Codex, PR #13: the setting
// stopped reaching the engine when the panel replaced the old list), and a change to it changes the request, so the
// panel runs again.
import { describe, expect, it } from 'vitest';
import { buyNextRequest, requestKey } from './buynext';

const t = { num_harvests: 40, stats: { PlayTime: 36000 } };

describe('buy next request', () => {
  it('passes the Gold per run setting (null: the save average)', () => {
    expect(buyNextRequest(t, { aim: 'human', harvestsPerHour: null, goldPerRun: 450 }).goldPerRun).toBe(450);
    expect(buyNextRequest(t, { aim: 'human', harvestsPerHour: null, goldPerRun: null }).goldPerRun).toBeNull();
  });
  it('changes when Gold per run changes, so the panel runs the engine again', () => {
    const a = requestKey(buyNextRequest(t, { aim: 'human', harvestsPerHour: 2, goldPerRun: 300 }));
    const b = requestKey(buyNextRequest(t, { aim: 'human', harvestsPerHour: 2, goldPerRun: 600 }));
    expect(a).not.toBe(b);
  });
  it('keeps the harvests per hour rule (Town sheet setting, else the save average)', () => {
    expect(buyNextRequest(t, { aim: 'scripted', harvestsPerHour: 3, goldPerRun: null })).toMatchObject({ aim: 'scripted', harvestsPerHour: 3 });
    expect(buyNextRequest(t, { aim: 'human', harvestsPerHour: null, goldPerRun: null }).harvestsPerHour).toBe(4);
  });
});
