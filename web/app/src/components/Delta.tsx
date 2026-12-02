/** A numbered step badge: the same number as the move in the lists and the step player. */
export function Delta({ n }: { n: number }) {
  return <span class="step-badge" aria-label={`move ${n}`}>{n}</span>;
}
