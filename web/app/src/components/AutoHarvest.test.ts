import { describe, expect, it } from 'vitest';
import { autoHarvestLine } from './AutoHarvest';
import { mockHelper } from '../helper/client';

describe('auto-harvest switch', () => {
  it('is off by default and says so', async () => {
    const h = mockHelper(() => null);
    const s = await h.autoHarvest();
    expect(s.on).toBe(false);
    expect(autoHarvestLine(s)).toMatch(/^Off/);
  });
  it('turns on and off', async () => {
    const h = mockHelper(() => null);
    expect((await h.setAutoHarvest(true)).on).toBe(true);
    expect((await h.autoHarvest()).on).toBe(true);
    expect((await h.setAutoHarvest(false)).on).toBe(false);
  });
  it('says why it waits, in plain words', () => {
    const base = { on: true, supported: true, away_secs: 600 };
    expect(autoHarvestLine({ ...base, reason: 'you are here' })).toMatch(/last 10 minutes/);
    expect(autoHarvestLine({ ...base, reason: 'not in front' })).toMatch(/never brings it forward/);
    expect(autoHarvestLine({ ...base, reason: 'harvest failed', detail: 'the Harvest button is dimmed' })).toMatch(/dimmed/);
    expect(autoHarvestLine({ on: false, supported: false, why_unsupported: 'needs NumPy' })).toMatch(/Not available.*NumPy/);
  });
});

describe('auto-harvest switch on the dev PC', () => {
  it('says when the timer still harvests while the switch is off', () => {
    expect(autoHarvestLine({ on: false, supported: true, reason: 'timer', detail: 'the the dev PC timer still harvests on its own' }))
      .toMatch(/^Off here, but the the dev PC timer still harvests/);
  });
});
