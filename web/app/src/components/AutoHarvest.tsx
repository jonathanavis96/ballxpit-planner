import { signal } from '@preact/signals';
import { useEffect, useState } from 'preact/hooks';
import { HelperError, type AutoHarvestStatus, type Helper } from '../helper/client';

const POLL_MS = 30_000;

/** What the helper says it is doing, in plain words (helper/autoharvest_player.py reasons). */
export function autoHarvestLine(s: AutoHarvestStatus | null): string {
  if (!s) return '';
  if (!s.supported) return s.why_unsupported ? `Not available with this helper: ${s.why_unsupported}.` : 'Not available with this helper.';
  if (!s.on) return s.reason === 'timer' ? `Off here, but ${s.detail ?? 'the the dev PC timer still harvests'}.` : 'Off. Nothing happens on its own.';
  const mins = Math.round((s.away_secs ?? 600) / 60);
  const at = (iso?: string | null) => (iso ? new Date(iso).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' }) : '');
  switch (s.reason) {
    case 'harvested': return `Harvested at ${at(s.last_harvest?.at) || at(s.last_tick)}. The next one is ready in about 10 minutes.`;
    case 'you are here': return `Waiting: you used the PC in the last ${mins} minutes.`;
    case 'not in front': return 'Waiting: the game is not the window in front (it never brings it forward).';
    case 'not ready': return `Waiting: the next harvest is ready${s.harvest_due_at ? ` at ${at(s.harvest_due_at)}` : ' soon'}.`;
    case 'busy': return 'Waiting: the helper is busy with another job.';
    case 'harvest failed': return `The last try stopped: ${s.detail ?? 'see the helper'}. It tries again later.`;
    case 'no save': return `Waiting: ${s.detail ?? 'the save could not be read'}.`;
    case 'off': return s.detail && s.detail !== 'switched off' ? `Stopped: ${s.detail}.` : 'On: the first look is within a minute.';
    default: return s.detail ? `On: ${s.detail}.` : 'On.';
  }
}

/** What the helper last said, shared by the top-bar switch (components/GameControls) and the panel on the Apply sheet. */
export const autoHarvest = signal<{ h: Helper; s: AutoHarvestStatus | null; error: string | null } | null>(null);
export const AUTO_OLD = 'This helper is older than the auto-harvest: download the new helper to use it.';
/** bumped by every question and every switch: an older, slower answer never overwrites a newer one */
let gen = 0;

async function readStatus(h: Helper) {
  const n = ++gen;
  try {
    const s = await h.autoHarvest();
    if (n === gen) autoHarvest.value = { h, s, error: null };
  } catch (e) {
    if (n !== gen) return;
    const old = e instanceof HelperError && e.code === 'other' && /not found|404/.test(e.message);
    autoHarvest.value = { h, s: autoHarvest.value?.h === h ? autoHarvest.value.s : null, error: old ? AUTO_OLD : (e as Error).message };
  }
}

/** One poll for every switch on the page: the first one mounted starts it, the last one stops it. */
let users = 0;
let timer: ReturnType<typeof setInterval> | null = null;
let polled: Helper | null = null;
const onVisible = () => { if (document.visibilityState === 'visible' && polled) void readStatus(polled); };
export function useAutoHarvestPoll(h: Helper | null) {
  useEffect(() => {
    if (!h) return;
    users++;
    if (polled !== h || !timer) {
      if (timer) clearInterval(timer);
      polled = h;
      void readStatus(h);
      timer = setInterval(onVisible, POLL_MS);
      document.addEventListener('visibilitychange', onVisible);  // back to the tab: the state now, not 30 s late
    }
    return () => {
      if (--users <= 0 && timer) {
        clearInterval(timer); timer = null; polled = null;
        document.removeEventListener('visibilitychange', onVisible);
      }
    };
  }, [h]);
}

/** Switch it on or off; resolves to the helper's answer and shares it. Rejects with the helper's error (the caller
 *  shows it); the last known status stays. */
export async function setAutoHarvestOn(h: Helper, on: boolean): Promise<AutoHarvestStatus> {
  const n = ++gen;
  const s = await h.setAutoHarvest(on);
  if (n === gen) autoHarvest.value = { h, s, error: null };
  return s;
}

async function flip(h: Helper, on: boolean) {
  try {
    await setAutoHarvestOn(h, on);
  } catch (e) {
    autoHarvest.value = { h, s: autoHarvest.value?.h === h ? autoHarvest.value.s : null, error: (e as Error).message };
  }
}

function useSwitch(h: Helper | null) {
  useAutoHarvestPoll(h);
  const [saving, setSaving] = useState(false);
  const cur = h && autoHarvest.value?.h === h ? autoHarvest.value : null;
  const s = cur?.s ?? null;
  const on = !!s?.on;
  const can = !!h && !!s && (s.supported || on);
  const line = cur?.error ?? (s ? autoHarvestLine(s) : 'Asking the helper…');
  const toggle = async () => {
    if (!h || !s) return;
    setSaving(true);
    try { await flip(h, !on); } finally { setSaving(false); }
  };
  return { s, on, can, line, saving, toggle };
}

/** The panel on the Apply sheet: what the switch does and what it is doing now. OFF by default. While on, the helper
 *  harvests by itself when the player has been away 10 minutes, the game is the window in front and a harvest is
 *  ready; any key, mouse move or controller input stops it before its next press. */
export function AutoHarvest({ h }: { h: Helper }) {
  const { on, can, line, saving, toggle } = useSwitch(h);
  return (
    <section class="auto-harvest" aria-labelledby="ah-h">
      <div class="ah-head">
        <div>
          <h3 id="ah-h">Auto-harvest while you are away</h3>
          <p class="ah-lede">When you have not touched this PC for 10 minutes, the game is the window in front and a
            harvest is ready, the helper harvests the town as it is, from its last launch. It moves nothing and spends
            nothing. Any key, mouse move or controller input stops it at once. The same switch is in the top bar (Auto-harvest).</p>
        </div>
        <button type="button" role="switch" aria-checked={on} class={`ah-switch${on ? ' is-on' : ''}`}
          disabled={!can || saving} onClick={toggle} aria-describedby="ah-line">
          <span class="ah-knob" aria-hidden="true" /><span class="ah-state">{on ? 'On' : 'Off'}</span>
        </button>
      </div>
      <p id="ah-line" class="ah-line" role="status">{line}</p>
    </section>
  );
}
