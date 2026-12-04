// The aim as a dial: 0° right, 90° straight up, 180° left, the game's limits (20-160) marked, and the aim to set. The game
// shows the preview line but no number, so the dial and the words say how the line should lean.
import { AIM_MAX_DEG, AIM_MIN_DEG, aimLean } from '../lib/aimReach';

export function AimDial({ deg }: { deg: number }) {
  const at = (d: number, r: number): [number, number] => [60 + Math.cos((d * Math.PI) / 180) * r, 58 - Math.sin((d * Math.PI) / 180) * r];
  const pt = (d: number, r: number) => at(d, r).map((v) => v.toFixed(2)).join(' ');
  return (
    <figure class="aim-dial">
      <svg viewBox="0 0 120 66" role="img" aria-label={`Aim ${deg.toFixed(1)} degrees: ${aimLean(deg)}`}>
        <path class="ad-arc" d={`M${pt(AIM_MIN_DEG, 42)}A42 42 0 0 0 ${pt(AIM_MAX_DEG, 42)}`} />
        <path class="ad-fan" d={`M60 58L${pt(0, 20)}A20 20 0 0 0 ${pt(deg, 20)}Z`} />
        <line class="ad-base" x1="10" x2="110" y1="58" y2="58" />
        {[20, 45, 90, 135, 160].map((d) => <line key={d} class="ad-tick" x1={at(d, 39)[0]} y1={at(d, 39)[1]} x2={at(d, 45)[0]} y2={at(d, 45)[1]} />)}
        <text x="112" y="55" class="ad-lbl">0°</text>
        <text x="60" y="9" class="ad-lbl">90°</text>
        <text x="8" y="55" class="ad-lbl">180°</text>
        <line class="ad-aim" x1="60" y1="58" x2={at(deg, 46)[0]} y2={at(deg, 46)[1]} />
        <circle class="ad-dot" cx="60" cy="58" r="3.4" />
      </svg>
      <figcaption><b>{deg.toFixed(1)}°</b><span>{aimLean(deg)}</span></figcaption>
    </figure>
  );
}
