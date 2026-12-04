import { describe, expect, it } from 'vitest';
import { EARLY_MS, earlyTarget } from './earlyClick';

// plain objects: the suite runs without a DOM
const btn = (text: string, o: { isConnected?: boolean; disabled?: boolean } = {}) =>
  ({ textContent: ` ${text} `, isConnected: o.isConnected ?? true, disabled: !!o.disabled }) as unknown as HTMLButtonElement;
const page = (...b: HTMLButtonElement[]) => ({ querySelectorAll: () => b }) as unknown as ParentNode;

describe('earlyTarget', () => {
  const demo = btn('Try the demo'), off = btn('Off', { disabled: true });
  it('is the pressed button', () => expect(earlyTarget({ at: 100, el: demo, text: 'Try the demo' }, 200, page())).toBe(demo));
  it('drawn again: the button that says the same', () => {
    expect(earlyTarget({ at: 100, el: btn('Try the demo', { isConnected: false }), text: 'Try the demo' }, 200, page(off, demo))).toBe(demo);
  });
  it('nothing for an old press, a disabled button, one that is gone, or none', () => {
    expect(earlyTarget({ at: 0, el: demo, text: '' }, EARLY_MS + 1, page())).toBeNull();
    expect(earlyTarget({ at: 0, el: off, text: 'Off' }, 1, page())).toBeNull();
    expect(earlyTarget({ at: 0, el: btn('x', { isConnected: false }), text: 'x' }, 1, page(demo))).toBeNull();
    expect(earlyTarget(null, 1, page())).toBeNull();
  });
});
