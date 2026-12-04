import { useState } from 'preact/hooks';
import { demo, go, loadError, loadSave, readyHelper, reloadError, reloadSave, saveSource, setPlayMode } from '../state';
import { endDemo } from '../lib/demo';
import { savePicker } from '../lib/savePicker';
import { UIIcon } from './Icon';

/** Reload save, always in the top bar: the open save read again from the helper or the granted file (the page also
 *  does this by itself when the game writes it, lib/saveWatch.ts); with neither, the save picker in the last folder. */
export function ReloadSave() {
  const [busy, setBusy] = useState(false);
  const src = saveSource.value, h = readyHelper.value;
  const from = src?.kind === 'file' ? `the file ${src.handle.name}` : (src?.kind === 'helper' || (h && !h.mock && !demo.value)) ? 'the game PC, through the helper' : null;
  const press = async () => {
    if (busy) return;
    setBusy(true);
    reloadError.value = null;
    const wasDemo = demo.value;
    try {
      const r = await reloadSave();
      if (r === 'failed') { reloadError.value = loadError.value ?? 'The save could not be read again.'; return; }
      if (r === 'read') { if (wasDemo) endDemo(); return; } // a real save (the remembered file): the demo is over
      if (!savePicker.native) { go('start'); return; } // Firefox, Safari: the start page's file button
      const f = await savePicker.pick();
      if (!f) return;
      setPlayMode('manual', false); // a save opened from a picker is Manual, as on the start page
      const handle = await savePicker.last();
      if (await loadSave(new Uint8Array(await f.arrayBuffer()), f.name, { source: handle ? { kind: 'file', handle } : null }) && !loadError.value) endDemo();
      else if (loadError.value) reloadError.value = loadError.value;
    } catch (e) {
      loadError.value = (e as Error).message;
      reloadError.value = (e as Error).message;
    } finally {
      setBusy(false);
    }
  };
  return (
    <button type="button" class="reload-save" aria-label="Reload save" onClick={press} disabled={busy} aria-busy={busy}
      title={from ? `Read the save again from ${from}. It also updates by itself when the game saves.` : 'Open your save (meta1.yankai)'}>
      <UIIcon name="reset" /><span class="mast-label">{busy ? 'Reading…' : 'Reload save'}</span>
    </button>
  );
}
