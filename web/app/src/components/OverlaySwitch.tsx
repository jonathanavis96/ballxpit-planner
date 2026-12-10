// "Overlay on the game: on/off": the helper's panel on top of the game (what it is doing, a countdown), for players with one
// screen. Only a helper that reports the setting has the switch.
import { useState } from 'preact/hooks';
import type { Helper } from '../helper/client';
import { helperStatus } from '../state';
import { ErrorLine } from './ErrorLine';
import { PanelTest } from './PanelTest';

export function OverlaySwitch({ h }: { h: Helper }) {
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const s = helperStatus.value;
  if (!h.setOverlay || typeof s?.overlay !== 'boolean') return null;
  const on = s.overlay;
  const toggle = async () => {
    setSaving(true); setError(null);
    try {
      const r = await h.setOverlay!(!on);
      if (helperStatus.value) helperStatus.value = { ...helperStatus.value, overlay: r.overlay };
    } catch (e) { setError((e as Error).message); } finally { setSaving(false); }
  };
  return (
    <section class="auto-harvest" aria-labelledby="ov-h">
      <div class="ah-head">
        <div>
          <h3 id="ov-h">Overlay on the game</h3>
          <p class="ah-lede">Shows what the helper is doing, with a countdown, on top of the game.</p>
        </div>
        <button type="button" role="switch" aria-checked={on} aria-labelledby="ov-h" class={`ah-switch${on ? ' is-on' : ''}`} disabled={saving} onClick={toggle}>
          <span class="ah-knob" aria-hidden="true" /><span class="ah-state">{on ? 'On' : 'Off'}</span>
        </button>
      </div>
      <ErrorLine message={error} />
      {on ? <PanelTest h={h} /> : null}
    </section>
  );
}
