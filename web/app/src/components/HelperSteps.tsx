/** What to do with the helper once it has downloaded: under the start page's Install helper, and in the game controls'
 *  prompt. `children` adds a last step. */
export function HelperSteps({ children }: { children?: preact.ComponentChildren }) {
  return (
    <ol class="gc-howto">
      <li>Double-click <code>ballxpit-helper.exe</code> on the PC you play on (if Windows warns: More info, Run anyway).</li>
      <li>This page opens again, connected.</li>
      {children ? <li>{children}</li> : null}
    </ol>
  );
}
