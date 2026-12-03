/** What to do with the helper once it has downloaded: under the start page's Install helper, and in the game controls'
 *  prompt. `children` adds a last step. */
export function HelperSteps({ children }: { children?: preact.ComponentChildren }) {
  return (
    <ol class="gc-howto">
      <li>On the game PC, double-click <code>ballxpit-helper.exe</code> once it has downloaded (Windows may warn about an unknown publisher: More info, then Run anyway).</li>
      <li>It finds your save and opens this page already connected; the Harvest buttons at the top then work.</li>
      {children ? <li>{children}</li> : null}
    </ol>
  );
}
