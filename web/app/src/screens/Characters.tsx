import { useEffect } from 'preact/hooks';
import { AD } from '../lib/appdata';
import { blueprints, characterRows, rankCharacters, type Ranked } from '../lib/characters';
import { charArt, loadCharArt } from '../lib/charArt';
import { num } from '../lib/format';
import { Portrait } from '../components/Portrait';
import { evaluation, helperStatus, town } from '../state';

const TIER_TAG: Record<Ranked['tier'], [string, string]> = {
  aura: ['Speeds up other houses', 'tag-afford'],
  house: ['Switches on a house', 'tag-afford'],
  unlock: ['Next unlock', 'tag-busy'],
  unbuilt: ['House not built', 'tag-short'],
  done: ['All unlocked', ''],
};

export function Characters() {
  const t = town.value!;
  const rows = characterRows(t).filter((r) => AD.characters[r.c.type]?.inGame !== false);
  const ranked = rankCharacters(rows, evaluation.value, t);
  const top = ranked[0] && ranked[0].tier !== 'done' ? ranked[0] : null;
  const bp = blueprints(t);
  const on = !!helperStatus.value;
  useEffect(() => { loadCharArt(); }, [on]);
  const gameArt = Object.keys(charArt.value).length > 0;

  return (
    <div class="characters">
      <h1 class="visually-hidden">Characters and blueprints</h1>
      {top ? (
        <section class="callout next-char" aria-labelledby="next-h">
          <Portrait type={top.row.c.type} size={72} />
          <div>
            <p class="eyebrow">Play next</p>
            <h2 id="next-h">{top.row.c.name}</h2>
            <p>{top.reason}</p>
          </div>
        </section>
      ) : null}

      <section aria-labelledby="ch-h">
        <div class="sec-head">
          <h2 id="ch-h">Who to play, in order <span class="count">{rows.length}</span></h2>
          <p class="hint">Best next unlock first: a house that speeds up other houses, then a house ability about to switch on, then the nearest harvest upgrade. Closer unlocks come first within each group.</p>
        </div>
        <ol class="char-list">
          {ranked.map((x) => {
            const r = x.row;
            const [tag, tagCls] = TIER_TAG[x.tier];
            return (
              <li key={r.c.type} class={`char-row${x === top ? ' is-top' : ''}`}>
                <span class="rank-no" aria-label={`Number ${x.rank}`}>{x.rank}</span>
                <Portrait type={r.c.type} size={48} />
                <div class="char-main">
                  <h3>{r.c.name} <span class="lvl">Level {r.shown}</span></h3>
                  <p class="char-why">{x.reason}</p>
                </div>
                <div class="char-xp">
                  <span class={`tag ${tagCls}`}>{tag}</span>
                  {r.xpNeeded ? (
                    <span class="xp">
                      <span class="xp-bar" aria-hidden="true"><span style={{ width: `${Math.min(100, (r.c.cur_xp / r.xpNeeded) * 100)}%` }} /></span>
                      <span class="muted">{num(r.c.cur_xp)} of {num(r.xpNeeded)} XP to level {r.shown + 1}</span>
                    </span>
                  ) : null}
                </div>
                <dl class="char-facts">
                  <div><dt>House</dt><dd>{r.houseName ? <>{r.houseName} <span class={r.abilityOn ? 'ok' : 'muted'}>{r.abilityOn ? '(ability on)' : '(ability from level 4)'}</span></> : <span class="muted">none</span>}</dd></div>
                  <div><dt>Harvest upgrades</dt><dd>{Object.keys(r.c.harvest_upgrades).map((k) => AD.harvestUpgrades[k]?.name ?? k).join(', ') || <span class="muted">none yet</span>}</dd></div>
                  <div><dt>Job</dt><dd>{r.job ?? <span class="muted">idle</span>}</dd></div>
                </dl>
              </li>
            );
          })}
        </ol>
        <p class="hint">Levels come from kills in runs. Harvest upgrades arrive at levels 3, 6 and 10. A house's ability switches on at level 4 and gets stronger at 7 and 9 (the game code; some guides say 10).
          {' '}{gameArt ? 'Pictures: the game\'s own art, read by your helper from the game on this PC.' : 'Pictures: drawn for this site. With the helper connected on the PC with the game, the game\'s own art shows instead.'}</p>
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
