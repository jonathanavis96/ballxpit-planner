// "Record this harvest": the helper records the game's monitor (never another one) and reads the run from the game's
// memory (read only), so the result can play the video and say how much of it the simulator replays bounce for bounce.
// Off until the player turns it on; this browser remembers the choice. Only a helper that can record shows it.
import { canRecord, recordHarvest } from '../state';

export function RecordSwitch({ compact = false }: { compact?: boolean }) {
  if (!canRecord.value) return null;
  const on = recordHarvest.value, id = compact ? 'rec-h-c' : 'rec-h';
  const toggle = () => { recordHarvest.value = !on; };
  const button = (
    <button type="button" role="switch" aria-checked={on} aria-labelledby={id} class={`ah-switch${on ? ' is-on' : ''}`} onClick={toggle}>
      <span class="ah-knob" aria-hidden="true" /><span class="ah-state">{on ? 'On' : 'Off'}</span>
    </button>
  );
  if (compact) {
    return (
      <div class="rec-row">
        <span id={id}>Record this harvest</span>
        {button}
      </div>
    );
  }
  return (
    <section class="auto-harvest" aria-labelledby={id}>
      <div class="ah-head">
        <div>
          <h3 id={id}>Record this harvest</h3>
          <p class="ah-lede">A video of the game's screen, played in the result, and how much of the run the simulator replays bounce for bounce. Kept on your PC: the last 20.</p>
        </div>
        {button}
      </div>
    </section>
  );
}
