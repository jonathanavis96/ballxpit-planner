import { useEffect } from 'preact/hooks';
import { AD } from '../lib/appdata';
import { blueprints, characterRows, lockedCharacters } from '../lib/characters';
import { loadCharArt } from '../lib/charArt';
import { num } from '../lib/format';
import { houseDoes } from '../lib/houses';
import { BlueprintNames } from '../components/BlueprintCard';
import { Portrait } from '../components/Portrait';
import { helperStatus, town } from '../state';

export function Characters() {
  const t = town.value!;
  const rows = characterRows(t);
  const locked = lockedCharacters(t);
  const bp = blueprints(t);
  const on = !!helperStatus.value;
  useEffect(() => { loadCharArt(); }, [on]);

  return (
    <div class="characters">
      <h1 class="visually-hidden">Characters and blueprints</h1>
      <section aria-labelledby="ch-h">
        <h2 id="ch-h">Characters <span class="count">{rows.length}</span></h2>
        <ul class="char-list">
          {rows.map((r) => {
            const does = houseDoes(r.house, r.c.lvl);
            const upgrades = Object.keys(r.c.harvest_upgrades).map((k) => AD.harvestUpgrades[k]?.name ?? k);
            const pct = r.xpNeeded ? Math.min(100, (r.c.cur_xp / r.xpNeeded) * 100) : 100;
            return (
              <li key={r.c.type} class="char-row">
                <Portrait type={r.c.type} size={56} />
                <div class="char-main">
                  <h3>{r.c.name} <span class="lvl">Level {r.shown}</span></h3>
                  <div class="char-xp">
                    <span class="xp-bar" aria-hidden="true"><span style={{ width: `${pct}%` }} /></span>
                    <span class="xp-num">{r.xpNeeded ? `${num(r.c.cur_xp)} / ${num(r.xpNeeded)} XP` : 'Top level'}</span>
                  </div>
                  {r.houseName ? <p><b>{r.houseName}:</b> {does}</p> : null}
                  {upgrades.length ? <p><b>Harvest:</b> {upgrades.join(', ')}</p> : null}
                  {r.next ? <p class="char-next">Level {r.next.shown}: {r.next.what}</p> : null}
                </div>
              </li>
            );
          })}
        </ul>
      </section>

      {locked.length ? (
        <section aria-labelledby="lk-h">
          <h2 id="lk-h">Locked <span class="count">{locked.length}</span></h2>
          <ul class="char-list is-locked">
            {locked.map((c) => (
              <li key={c.type} class={`char-row${c.ready ? ' is-ready' : ''}`}>
                <Portrait type={c.type} size={56} />
                <div class="char-main">
                  <h3>{c.name}</h3>
                  <p class="char-how">{c.how}</p>
                  {c.house ? <p><b>{c.house}:</b> {c.does}</p> : null}
                </div>
              </li>
            ))}
          </ul>
        </section>
      ) : null}

      <section aria-labelledby="bp-h">
        <h2 id="bp-h">Blueprints <span class="count">{bp.found} of {bp.total}</span></h2>
        <div class="bp-grid">
          {bp.groups.map((g) => (
            <div key={g.key} class={`bp-group ${g.missing.length ? 'is-short' : 'is-done'}`}>
              <h3>{g.biome} <span class="bp-tally">{g.missing.length ? `${g.owned.length} of ${g.owned.length + g.missing.length}` : '✓ complete'}</span></h3>
              {g.missing.length ? <p class="bp-missing"><span class="visually-hidden">Missing: </span><BlueprintNames list={g.missing} owned={false} /></p> : null}
              {g.owned.length ? <p class="bp-owned"><span class="visually-hidden">Owned: </span><BlueprintNames list={g.owned} owned /></p> : null}
            </div>
          ))}
        </div>
      </section>
    </div>
  );
}
