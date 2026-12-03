// Opening the save from the right folder. Where the browser has the File System Access API (Chrome, Edge), the picker
// is showOpenFilePicker with a fixed id, so the browser reopens the folder used last time, and the picked file's
// handle is kept in IndexedDB: it is passed as startIn next time (the picker opens in the save's own folder) and, while
// the browser still grants read access to it, the start page offers "Reload meta1.yankai" with no picker at all.
// Firefox and Safari have no such picker: the page falls back to <input type="file"> (the caller keeps one).
// A browser cannot open %USERPROFILE%\AppData\LocalLow by itself, so the first time the Copy folder line still helps.

/** The parts of FileSystemFileHandle this uses (lib.dom types it only partly, and only in some TS lib versions). */
export interface SaveHandle {
  kind?: string;
  name: string;
  getFile(): Promise<File>;
  queryPermission?(d: { mode: 'read' }): Promise<PermissionState>;
}

type Picker = (o: Record<string, unknown>) => Promise<SaveHandle[]>;

/** Where the last handle is kept: IndexedDB in the page, a Map in the tests. */
export interface HandleStore {
  get(): Promise<SaveHandle | undefined>;
  set(h: SaveHandle): Promise<void>;
}

export const PICKER_ID = 'ballxpit-save';

const DB = 'ballxpit', STORE = 'handles', KEY = 'save';

function idb(): Promise<IDBDatabase> {
  return new Promise((res, rej) => {
    const r = indexedDB.open(DB, 1);
    r.onupgradeneeded = () => r.result.createObjectStore(STORE);
    r.onsuccess = () => res(r.result);
    r.onerror = () => rej(r.error);
  });
}

async function tx<T>(mode: IDBTransactionMode, f: (s: IDBObjectStore) => IDBRequest): Promise<T> {
  const db = await idb();
  try {
    return await new Promise<T>((res, rej) => {
      const q = f(db.transaction(STORE, mode).objectStore(STORE));
      q.onsuccess = () => res(q.result as T);
      q.onerror = () => rej(q.error);
    });
  } finally { db.close(); }
}

/** The page's store: one key in IndexedDB. Any failure (private mode, no IndexedDB) reads as "nothing kept". */
export const idbStore: HandleStore = {
  async get() {
    try { return typeof indexedDB === 'undefined' ? undefined : await tx<SaveHandle | undefined>('readonly', (s) => s.get(KEY)); } catch { return undefined; }
  },
  async set(h) {
    try { if (typeof indexedDB !== 'undefined') await tx('readwrite', (s) => s.put(h, KEY)); } catch { /* not kept: fine */ }
  },
};

export interface SavePicker {
  /** true where showOpenFilePicker exists; false means use <input type="file"> */
  readonly native: boolean;
  /** Show the picker. Resolves to the file, or null when the reader cancelled it. */
  pick(): Promise<File | null>;
  /** The last picked save, when the browser still grants reading it without asking; else null. */
  last(): Promise<SaveHandle | null>;
}

export function createSavePicker(win: { showOpenFilePicker?: unknown }, store: HandleStore): SavePicker {
  const picker = typeof win.showOpenFilePicker === 'function' ? (win.showOpenFilePicker as Picker).bind(win) : null;
  return {
    native: !!picker,
    async pick() {
      if (!picker) return null;
      const prev = await store.get();
      const opts: Record<string, unknown> = {
        id: PICKER_ID,
        types: [{ description: 'BALL x PIT save', accept: { 'application/octet-stream': ['.yankai'] } }],
        multiple: false,
      };
      if (prev) opts.startIn = prev;
      let hs: SaveHandle[];
      try {
        hs = await picker(opts);
      } catch (e) {
        if ((e as Error)?.name === 'AbortError') return null;
        // a kept handle the browser no longer accepts as startIn (file moved or deleted): try once without it
        if (!prev) throw e;
        delete opts.startIn;
        try { hs = await picker(opts); } catch (e2) { if ((e2 as Error)?.name === 'AbortError') return null; throw e2; }
      }
      const h = hs[0];
      if (!h) return null;
      await store.set(h);
      return h.getFile();
    },
    async last() {
      if (!picker) return null;
      const h = await store.get();
      if (!h || typeof h.queryPermission !== 'function') return null;
      try { return (await h.queryPermission({ mode: 'read' })) === 'granted' ? h : null; } catch { return null; }
    },
  };
}

export const savePicker: SavePicker = createSavePicker((typeof window === 'undefined' ? {} : window) as { showOpenFilePicker?: unknown }, idbStore);
