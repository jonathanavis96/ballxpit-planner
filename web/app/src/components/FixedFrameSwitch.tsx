// The Fast harvest, a block of the helper's settings. The frame rate is not shown (5 Dec): the helper always
// holds the game at a fixed frame time during its harvest, at the rate it picks itself (helper/fixeddt.py exact_rate).
import { useState } from 'preact/hooks';
import type { Helper } from '../helper/client';
import { helperFps, helperStatus } from '../state';
import { FAST_HZ } from '../lib/framerate';
import { ErrorLine } from './ErrorLine';

/** "Fast harvest: on/off" (off by default), a block of its own: the helper runs its harvest at 1/25 s of game time a frame
 *  and the page simulates at the same, so the harvest is as exact as before and over in a few seconds. Only a helper that
 *  has the setting. */
export function FastHarvestSwitch({ h }: { h: Helper }) {
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const s = helperStatus.value?.fixed_frame;
  if (!h.setFixedFrame || !s?.available || s.fast === undefined) return null;
  const on = !!s.fast, own = helperFps.value?.fps;
  const x = own && own > FAST_HZ ? Math.round(own / FAST_HZ) : null;
  const toggle = async () => {
    setSaving(true); setError(null);
    try {
      const r = await h.setFixedFrame!({ fast: !on });
      if (helperStatus.value) helperStatus.value = { ...helperStatus.value, fixed_frame: r };
    } catch (e) { setError((e as Error).message); } finally { setSaving(false); }
  };
  return (
    <section class="auto-harvest" aria-labelledby="fast-h">
      <div class="ah-head">
        <div>
          <h3 id="fast-h">Fast harvest</h3>
          <p class="ah-lede">{on ? <>Harvests run{x ? <> about <b>{x}x</b></> : null} faster than real time, just as exact. Plans are scored the same way.</>
            : 'Run the harvest faster than real time, just as exact. Off: real time.'}</p>
        </div>
        <button type="button" role="switch" aria-checked={on} aria-labelledby="fast-h" class={`ah-switch${on ? ' is-on' : ''}`} disabled={saving} onClick={toggle}>
          <span class="ah-knob" aria-hidden="true" /><span class="ah-state">{on ? 'On' : 'Off'}</span>
        </button>
      </div>
      <ErrorLine message={error} />
    </section>
  );
}
