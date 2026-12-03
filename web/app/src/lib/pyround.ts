// Python 3 round(v, nd) for display rounding of the engine's numbers (planner._info, the metric points), so the app
// shows what the Python adapter shows. Moved from web/engine/src/py.ts.

/** Python 3 `round(v, nd)` for nd >= 0: correctly rounded decimal, ties to even on the exact binary value. */
export function pyRoundTo(v: number, nd: number): number {
  if (!Number.isFinite(v) || v === 0) return v;
  const a = Math.abs(v);
  if (a >= 1e21 || a < 2 ** -40 || nd > 20) return parseFloat(v.toFixed(Math.min(nd, 100)));
  // toFixed(100) is the exact decimal expansion of the double here (at most 92 fractional binary digits).
  const s = a.toFixed(100);
  const dot = s.indexOf(".");
  const head = s.slice(0, dot + 1 + nd);
  const rest = s.slice(dot + 1 + nd);
  const first = rest.charCodeAt(0) - 48;
  const tail = /[1-9]/.test(rest.slice(1));
  const lastDigit = head.charCodeAt(head.length - 1 - (nd === 0 ? 1 : 0)) - 48;
  const up = first > 5 || (first === 5 && (tail || lastDigit % 2 === 1));
  let digits = head.replace(".", "");
  if (up) {
    const arr = digits.split("").map(Number);
    let i = arr.length - 1;
    while (i >= 0 && arr[i] === 9) arr[i--] = 0;
    if (i < 0) arr.unshift(1);
    else arr[i]++;
    digits = arr.join("");
  }
  const intLen = digits.length - nd;
  const txt = nd ? `${digits.slice(0, intLen)}.${digits.slice(intLen)}` : digits;
  const r = parseFloat(txt);
  return v < 0 ? -r : r;
}
