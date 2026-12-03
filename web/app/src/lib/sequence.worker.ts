// The move order in a worker (lib/moveOrder.ts): one message in {map, base, final}, one out {steps} or {error}.
import { sequence } from './sequence';

self.onmessage = (e: MessageEvent) => {
  const { map, base, final } = e.data as { map: never; base: never; final: never };
  const post = (m: unknown) => (self as unknown as Worker).postMessage(m);
  try {
    post({ steps: sequence(map, base, final) });
  } catch (err) {
    post({ error: (err as Error).message });
  }
};
