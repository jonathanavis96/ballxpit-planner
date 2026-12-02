import { AD } from '../lib/appdata';
import { blueprints, characterRows, suggestNext } from '../lib/characters';
import { num } from '../lib/format';
import { evaluation, town } from '../state';

export function Characters() {
  const t = town.value!;
  const rows = characterRows(t).filter((r) => AD.characters[r.c.type]?.inGame !== false);
  const sug = suggestNext(rows, evaluation.value, t);
  const bp = blueprints(t);

  return (
    <div class="characters">
      <h1 class="visually-hidden">Characters and blueprints</h1>
      {sug ? (
        <section class="callout" aria-labelledby="next-h">
          <h2 id="next-h">Play {sug.row.c.name} next</h2>
          <p>{sug.reason}</p>
        </section>
      ) : null}

      <section aria-labelledby="ch-h">
        <h2 id="ch-h">Characters ({rows.length})</h2>
        <div class="table-wrap">
          <table class="chars">
            <thead>
              <tr>
                <th scope="col">Character</th><th scope="col" class="n">Level</th><th scope="col">XP to next level</th>
                <th scope="col">Next unlock</th><th scope="col">House</th><th scope="col">Harvest upgrades</th><th scope="col">Job</th>
              </tr>
            </thead>
            <tbody>
              {rows.map((r) => (
                <tr key={r.c.type} class={sug?.row === r ? 'is-suggested' : ''}>
                  <th scope="row">{r.c.name}</th>
                  <td class="n">{r.shown}</td>
                  <td>
                    {r.xpNeeded ? (
                      <span class="xp">
                        <span class="xp-bar" aria-hidden="true"><span style={{ width: `${Math.min(100, (r.c.cur_xp / r.xpNeeded) * 100)}%` }} /></span>
                        <span>{num(r.xpToNext ?? 0)} to go <span class="muted">({num(r.c.cur_xp)} of {num(r.xpNeeded)})</span></span>
                      </span>
                    ) : '–'}
                  </td>
                  <td>{r.next ? <>Level {r.next.shown}: {r.next.what} <span class="muted">({num(r.next.xpLeft)} XP)</span></> : 'Nothing new until stats only'}</td>
                  <td>{r.houseName ? <>{r.houseName}: <span class={r.abilityOn ? 'tag tag-afford' : 'tag tag-short'}>{r.abilityOn ? 'ability on' : 'ability off until level 4'}</span></> : <span class="muted">no house</span>}</td>
                  <td>{Object.keys(r.c.harvest_upgrades).map((k) => AD.harvestUpgrades[k]?.name ?? k).join(', ') || <span class="muted">none yet</span>}</td>
                  <td>{r.job ?? <span class="muted">idle</span>}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        <p class="hint">Levels come from kills in runs. Harvest upgrades arrive at levels 3, 6 and 10. A house's ability switches on at level 4 and gets stronger at 7 and 9 (the game code; some guides say 10).</p>
      </section>

      <section aria-labelledby="bp-h">
        <h2 id="bp-h">Blueprints: {bp.owned.length} owned, {bp.missingTotal} still to find</h2>
        <div class="bp-grid">
          {bp.groups.map((g) => (
            <div key={g.key} class="bp-group">
              <h3>{g.biome} <span class="muted">{g.completed ? 'completed' : 'not completed'}</span></h3>
              {g.missing.length ? (
                <p><b>Missing:</b> {g.missing.join(', ')}</p>
              ) : <p class="muted">All found.</p>}
              {g.owned.length ? <p class="muted">Owned: {g.owned.join(', ')}</p> : null}
            </div>
          ))}
        </div>
        <p class="hint">Each level drops the blueprints listed under it (game data). Starter buildings need no blueprint.</p>
      </section>
    </div>
  );
}
