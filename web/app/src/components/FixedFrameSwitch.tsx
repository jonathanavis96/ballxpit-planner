// "Fixed frame time: on/off": during a harvest the helper aims, it holds the game at exactly the frame rate the page simulates
// at, so the harvest can be predicted bounce for bounce. Only a helper that reports the setting has the switch.
import { useState } from 'preact/hooks';
import type { Helper } from '../helper/client';
import { helperFps, helperStatus, simFps } from '../state';
import { FAST_HZ } from '../lib/framerate';
import { FpsMismatch } from './Score';
import { ErrorLine } from './ErrorLine';

export function FixedFrameSwitch({ h }: { h: Helper }) {
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const s = helperStatus.value?.fixed_frame;
  if (!h.setFixedFrame || !s?.available) return null;
  const on = s.on, f = simFps.value;
  const toggle = async () => {
    setSaving(true); setError(null);
    try {
      const r = await h.setFixedFrame!({ on: !on });
      if (helperStatus.value) helperStatus.value = { ...helperStatus.value, fixed_frame: r };
    } catch (e) { setError((e as Error).message); } finally { setSaving(false); }
  };
  return (
    <section class="auto-harvest" aria-labelledby="ff-h">
      <div class="ah-head">
        <div>
          <h3 id="ff-h">Fixed frame rate</h3>
          <p class="ah-lede">{on && f?.dt ? <>The helper holds the game at exactly <b>{f.fps} fps</b> during its harvest, the rate this page simulates at.</>
            : 'Holds the game at exactly the rate this page simulates at during the helper\'s harvest.'} Back to normal right after.</p>
        </div>
        <button type="button" role="switch" aria-checked={on} aria-labelledby="ff-h" class={`ah-switch${on ? ' is-on' : ''}`} disabled={saving} onClick={toggle}>
          <span class="ah-knob" aria-hidden="true" /><span class="ah-state">{on ? 'On' : 'Off'}</span>
        </button>
      </div>
      {on ? <FpsMismatch /> : null}
      <ErrorLine message={error} />
      {on && s.fast !== undefined ? <FastHarvestSwitch h={h} /> : null}
    </section>
  );
}

/** "Fast harvest: on/off" (off by default): the helper runs its harvest at 1/25 s of game time a frame and the page simulates
 *  at the same, so the harvest is as exact as before and over in a few seconds. Only a helper that has the setting. */
function FastHarvestSwitch({ h }: { h: Helper }) {
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const s = helperStatus.value?.fixed_frame;
  if (!h.setFixedFrame || !s) return null;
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
    <div class="ah-head">
      <div>
        <h3 id="fast-h">Fast harvest</h3>
        <p class="ah-lede">{on ? <>Harvests run{x ? <> about <b>{x}x</b></> : null} faster than real time, just as exact. Plans are scored the same way.</>
          : 'Run the harvest faster than real time, just as exact. Off: real time.'}</p>
      </div>
      <button type="button" role="switch" aria-checked={on} aria-labelledby="fast-h" class={`ah-switch${on ? ' is-on' : ''}`} disabled={saving} onClick={toggle}>
        <span class="ah-knob" aria-hidden="true" /><span class="ah-state">{on ? 'On' : 'Off'}</span>
      </button>
      <ErrorLine message={error} />
    </div>
  );
}
