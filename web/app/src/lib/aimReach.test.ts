import { describe, expect, it } from 'vitest';
import { aimLean, outOfReach, WALK_X } from './aimReach';

describe('what a player can reach by hand', () => {
  it('reads the aim off the screen: side and angle from straight up', () => {
    expect(aimLean(34.5)).toBe('leaning right, 55.5° from straight up');
    expect(aimLean(145)).toBe('leaning left, 55.0° from straight up');
    expect(aimLean(90.2)).toBe('straight up');
  });
  it('accepts the game\'s limits themselves', () => {
    expect(outOfReach(WALK_X[0], 20)).toBeNull();
    expect(outOfReach(WALK_X[1], 160)).toBeNull();
    expect(outOfReach(18.98130226135254, 25.1)).toBeNull(); // a launch recorded by the game
  });
  it('refuses an aim outside 20-160 degrees and a spot outside the lift\'s chunk', () => {
    expect(outOfReach(22, 17)).toMatch(/between 20° and 160°/);
    expect(outOfReach(22, 163)).toMatch(/between 20° and 160°/);
    expect(outOfReach(13.317, 113)).toMatch(/only the helper/); // written through the save, 2 Dec
    expect(outOfReach(26, 90)).toMatch(/only the helper/);
  });
});
