// The harvest's frame rate and the Fast harvest, two blocks of the helper's settings. The frame rate is not a switch: the
// helper always holds the game at a fixed frame time during its harvest (without it the harvest is not exact), at the
// rate it picks itself, the highest one at or below the monitor's refresh rate whose launch gap stays exact (helper/
// fixeddt.py exact_rate; 172 fps on a 240 Hz monitor). This block only shows it. Only a helper that reports it.
import { useState } from 'preact/hooks';
import type { Helper } from '../helper/client';
import { helperFixed, helperFps, helperStatus, simFps } from '../state';
import { FAST_HZ } from '../lib/framerate';
import { FpsMismatch } from './Score';
import { ErrorLine } from './ErrorLine';

/** "Frame rate: 172 fps, picked for an exact harvest (your monitor: 240 Hz)": the rate the helper holds the game at during
 *  its harvest and every score here uses. */
export function FrameRateSetting() {
  const s = helperStatus.value?.fixed_frame, hf = helperFixed.value;
  if (!s?.available || !hf) return null;
  const f = simFps.value, picked = hf.rate;
  const mon = picked?.refresh ? ` (your monitor: ${picked.refresh} Hz)` : '';
  return (
    <section class="auto-harvest" aria-labelledby="ff-h">
      <div class="ah-head">
        <div>
          <h3 id="ff-h">Frame rate</h3>
          <p class="ah-lede" title={hf.held ? `Your PC held ${Math.round(hf.held)} fps in recent harvests.` : undefined}>
            {hf.fast ? <><b>{FAST_HZ} fps</b> with the Fast harvest on{picked ? `; off: ${picked.fps} fps, picked for an exact harvest${mon}` : ''}. </>
              : picked ? <><b>{picked.fps} fps</b>, picked for an exact harvest{mon}. </>
                : f?.dt ? <>The helper holds the game at exactly <b>{f.fps} fps</b> during its harvest, the rate this page simulates at. </> : null}
            Exact at any rate; if your PC draws fewer frames, the harvest just plays a little slower.</p>
        </div>
      </div>
      {f?.from !== 'picked' && f?.from !== 'fast' ? <FpsMismatch /> : null}
    </section>
  );
}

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
