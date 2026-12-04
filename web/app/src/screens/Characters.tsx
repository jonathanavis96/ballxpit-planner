import { useEffect } from 'preact/hooks';
import { AD } from '../lib/appdata';
import { blueprints, characterRows, lockedCharacters } from '../lib/characters';
import { loadCharArt } from '../lib/charArt';
import { num, num1 } from '../lib/format';
import { houseDoes } from '../lib/houses';
import { BlueprintNames } from '../components/BlueprintCard';
import { Portrait } from '../components/Portrait';
import { costLine, hasGuildHall, noRerollLine, pctText, unlockLine, upgradeList } from '../lib/reroll';
import { currentBuyRequest } from '../lib/buyStore';
import { requestKey } from '../lib/buynext';
import { ensureReroll, rerollState } from '../lib/rerollStore';
import { helperStatus, searching, town } from '../state';

export function Characters() {
  const t = town.value!;
  const open = hasGuildHall(t);
  const busy = searching.value;
  // again whenever what it is scored on changes (aim mode, frame rate, the page's layout or launch)
  const req = currentBuyRequest();
  const key = req ? requestKey(req) : '';
  useEffect(() => { if (open && !busy) ensureReroll(t); }, [t, open, busy, key]);
  const rs = open && rerollState.value?.town === t ? rerollState.value : null;
  const best = new Map((rs?.out?.rows ?? []).filter((r) => r.worth).map((r) => [r.char, r]));
  const small = rs?.out?.rows.find((r) => !r.worth) ?? null;
  // characters worth a re-roll first, the biggest gain first; the rest as the game lists them
  const rows = characterRows(t).map((r, i) => ({ r, i, rr: best.get(r.c.type) }))
    .sort((a, b) => (b.rr?.gainH ?? -Infinity) - (a.rr?.gainH ?? -Infinity) || a.i - b.i);
  const locked = lockedCharacters(t);
  const bp = blueprints(t);
  const on = !!helperStatus.value;
  useEffect(() => { loadCharArt(); }, [on]);

  return (
    <div class="characters">
      <h1 class="visually-hidden">Characters and blueprints</h1>
      <section aria-labelledby="ch-h">
        <h2 id="ch-h">Characters <span class="count">{rows.length}</span></h2>
        <p class="reroll-note">{!open ? unlockLine(t)
          : rs?.error ? `Re-roll advice failed: ${rs.error}`
          : rs?.prog ? `Working out the best re-rolls${rs.prog.total ? ` · ${Math.min(rs.prog.done + 1, rs.prog.total)} of ${rs.prog.total}` : ''}…`
          : rs?.out ? (best.size ? `Guild Hall re-rolls, best first (${rs.out.aim === 'scripted' ? 'helper aim' : 'hand aim'}).` : noRerollLine(small))
          : busy ? 'Re-roll advice waits for the search to end.' : null}</p>        <ul class="char-list">
          {rows.map(({ r, rr }) => {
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
                  {rr ? (
                    <p class="char-reroll" title={`${rr.tried} outcomes scored. Chance one re-roll lands it: ${Math.round(rr.chance * 100)} %.`}>
                      <b>Re-roll to:</b> {upgradeList(rr.best)} <b class="gain">{pctText(rr.gainPct)}</b>{' '}
                      <span class="char-reroll-cost">+{num1(rr.gainH)}/h · {costLine(rr)}</span>
                    </p>
                  ) : null}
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
