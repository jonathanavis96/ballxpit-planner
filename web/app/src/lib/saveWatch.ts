// The save follows the game: when the game writes meta1.yankai (a pit run ended, a building was bought, a harvest),
// the page reads it again by itself, so every sheet shows the new levels, XP, unlocks and stock without a button.
// It watches the place the open save came from: the helper (its GET /api/save/stamp, a stat of the file; an older
// helper's /api/status save_sha1, less often) or the file the player granted the page (its size and modified time).
// A save the page cannot read yet (the game still writing it) is tried again once the file changes again.

export interface WatchSource {
  /** who the save came from: a new key starts the watch afresh */
  key: object;
  /** a short text that changes whenever the file is written; null: no file there now */
  stamp(): Promise<string | null>;
  read(): Promise<Uint8Array>;
  /** ms between looks while the page is in view */
  every: number;
}

export interface WatchHost {
  /** where the open save came from, now (null: nothing to watch: the demo, a file without a handle) */
  source(): WatchSource | null;
  /** a search, a helper job or a load is on: look again later (a job's own end reads the save) */
  busy(): boolean;
  /** the sha1 of the open save (null while it is being worked out) */
  loadedSha1(): string | null;
  /** open the newer save; false when it could not be read (try again when the file changes) */
  reload(bytes: Uint8Array): Promise<boolean>;
  sha1(bytes: Uint8Array): Promise<string>;
}

export interface SaveWatch {
  /** one look; resolves to what it did */
  tick(): Promise<'none' | 'same' | 'busy' | 'unchanged' | 'reloaded' | 'unreadable' | 'error'>;
}

export function createSaveWatch(host: WatchHost): SaveWatch {
  let key: object | null = null;
  /** the stamp of the file the open save matches (or that could not be read) */
  let seen: string | null = null;
  let running = false;
  return {
    async tick() {
      if (running) return 'busy';
      const src = host.source();
      if (!src) { key = null; seen = null; return 'none'; }
      if (src.key !== key) { key = src.key; seen = null; }
      running = true;
      try {
        const s = await src.stamp();
        if (host.source()?.key !== key) return 'none';
        if (s == null || s === seen) return 'same';
        if (host.busy() || !host.loadedSha1()) return 'busy';
        const bytes = await src.read();
        if (host.source()?.key !== key || host.busy()) return 'busy';
        if ((await host.sha1(bytes)) === host.loadedSha1()) { seen = s; return 'unchanged'; }
        const ok = await host.reload(bytes);
        seen = s; // an unreadable one is tried again only once the file changes again (no read every few seconds)
        return ok ? 'reloaded' : 'unreadable';
      } catch {
        return 'error';
      } finally {
        running = false;
      }
    },
  };
}

/** Run `w` every `every()` ms while the page is in view (every 30 s at most while hidden), and at once when it comes back.
 *  One chain of looks only: a look started earlier that ends after the page came back schedules nothing. */
export function startSaveWatch(w: SaveWatch, every: () => number, doc: Pick<Document, 'hidden' | 'visibilityState' | 'addEventListener' | 'removeEventListener'> = document): () => void {
  let timer: ReturnType<typeof setTimeout> | undefined;
  let stopped = false, chain = 0;
  const loop = (delay: number) => {
    const mine = ++chain;
    clearTimeout(timer);
    timer = setTimeout(() => void w.tick().finally(() => {
      if (!stopped && mine === chain) loop(doc.hidden ? Math.max(every(), 30_000) : every());
    }), delay);
  };
  const back = () => { if (doc.visibilityState === 'visible') loop(0); };
  doc.addEventListener?.('visibilitychange', back);
  loop(doc.hidden ? Math.max(every(), 30_000) : every());
  return () => { stopped = true; clearTimeout(timer); doc.removeEventListener?.('visibilitychange', back); };
}

/** A save the page opened unchanged in where its buildings stand (same ids, types and places): the editor's own
 *  changes on top of it still apply. */
export function sameBuildings(a: { id: number; type: string; x: number; y: number; rot: number; planned?: boolean }[] | undefined,
  b: { id: number; type: string; x: number; y: number; rot: number; planned?: boolean }[] | undefined): boolean {
  if (!a || !b) return false;
  const pa = a.filter((x) => !x.planned), pb = new Map(b.filter((x) => !x.planned).map((x) => [x.id, x]));
  if (pa.length !== pb.size) return false;
  return pa.every((x) => { const y = pb.get(x.id); return !!y && y.type === x.type && y.x === x.x && y.y === x.y && y.rot === x.rot; });
}
