// "Fixed frame time: on/off": during a harvest the helper aims, it holds the game at exactly the frame rate the page simulates
// at, so the harvest can be predicted bounce for bounce. Only a helper that reports the setting has the switch.
import { useState } from 'preact/hooks';
import type { Helper } from '../helper/client';
import { helperStatus, simFps } from '../state';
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
    </section>
  );
}
