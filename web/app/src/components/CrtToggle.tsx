import { crt } from '../lib/crt';

/** A little pixel TV: the CRT switch at the top right, as in the game's settings. */
function TvIcon() {
  return (
    <svg class="ui-icon" viewBox="0 0 16 16" width="16" height="16" shape-rendering="crispEdges" aria-hidden="true">
      <path fill="currentColor" d="M5 1h2v1h2v-1h2v1h-1v1h-1v1h6v10h-14v-10h6v-1h-1v-1h-1zM3 6v6h8v-6zM12 6v2h1v-2zM12 9v1h1v-1z" />
    </svg>
  );
}

export function CrtToggle() {
  const on = crt.value;
  return (
    <button type="button" class={`crt-toggle${on ? ' is-on' : ''}`} aria-pressed={on}
      title={on ? 'Turn the CRT screen off' : 'Turn the CRT screen on (the game\'s pixel grid and scanlines)'}
      onClick={() => { crt.value = !on; }}>
      <TvIcon /><span class="crt-label">CRT</span><span class="crt-state" aria-hidden="true">{on ? 'on' : 'off'}</span>
    </button>
  );
}
