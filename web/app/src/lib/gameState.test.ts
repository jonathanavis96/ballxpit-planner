import { describe, expect, it } from 'vitest';
import { openFromFailure } from './gameState';

describe('openFromFailure', () => {
  it('reads the helper\'s own words (helper/live.py, server.py, BxpAgent.cs)', () => {
    expect(openFromFailure('The helper said: the game window is not open')).toBe(false);
    for (const m of ['the game is minimised', 'the game is behind another window', 'the game window is off its monitor',
      'another window came to the front during the capture']) expect(openFromFailure(m)).toBe(true);
    expect(openFromFailure('a job is using the game PC; the live view waits until it ends')).toBeNull();
    expect(openFromFailure('The helper is not answering on this PC.')).toBeNull();
  });
});
