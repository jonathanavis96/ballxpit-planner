import { useEffect } from 'preact/hooks';
import { AD } from '../lib/appdata';
import { blueprints, characterRows, lockedCharacters } from '../lib/characters';
import { loadCharArt } from '../lib/charArt';
import { num, num1 } from '../lib/format';
import { houseDoes } from '../lib/houses';
import { BlueprintNames } from '../components/BlueprintCard';
import { Portrait } from '../components/Portrait';
import { costLine, guideLine, hasGuildHall, noRerollLine, notWorthLine, paceOf, paysBack, ruleGain, ruleLine, topLine, topShown, unlockLine } from '../lib/reroll';
import { currentBuyRequest } from '../lib/buyStore';
import { requestKey } from '../lib/buynext';
import { ensureReroll, rerollState } from '../lib/rerollStore';
import { ensurePlayOrder, playBusy, playEnded, playState } from '../lib/playStore';
import { runGoldLine, whyNot, xpLine } from '../lib/playRows';
import type { PlayRow } from '../engine';
import { helperStatus, searching, town } from '../state';

/** The one plain line for a row: what its next unlock does (the engine's target; the house's own words). */
function nextLine(p: PlayRow | undefined, house: string | null, houseName: string | null): string | null {
  if (!p) return null;
  const u = p.target;
  if (!u) return 'Everything unlocked.';
  const parts: string[] = [];
  if (u.upgrades) parts.push(u.upgrades === 1 ? 'a new harvest upgrade' : `${u.upgrades} new harvest upgrades`);
  const tierLvl = AD.houseAbilityLvls.indexOf(u.shown - 1);
  if (house && houseName && tierLvl >= 0) {
    const does = houseDoes(house, u.shown - 1);
    const what = tierLvl === 0 ? `the ${houseName} starts working` : `a stronger ${houseName}`;
    parts.push(u.houseTier != null ? `${what}${does ? ` (${does})` : ''}` : `${what} once you build it`);
  }
  return `Level ${u.shown}: ${parts.join(', and ') || 'more strength in runs'}.`;
}

export function Characters() {
  const t = town.value!;
  const open = hasGuildHall(t);
  const busy = searching.value;
  const list = characterRows(t);
  const types = list.map((r) => r.c.type);
  // again whenever what it is scored on changes (aim mode, frame rate, the page's layout or launch)
  const req = currentBuyRequest();
  const key = req ? requestKey(req) : '';
  // paybacks in days at the page's pace (lib/reroll.ts paceOf)
  const hph = req?.harvestsPerHour ?? null;
  const pace = paceOf(hph);
  useEffect(() => { if (!busy) ensurePlayOrder(t, types); }, [t, busy, key, types.join(',')]);
  const ps = playState.value?.town === t ? playState.value : null;
  const ordering = playBusy(t);
  // the re-roll advice after the order (both take every core)
  useEffect(() => { if (open && !busy && playEnded(t)) ensureReroll(t); }, [t, open, busy, key, ordering]);
  const rs = open && rerollState.value?.town === t ? rerollState.value : null;
  const best = new Map((rs?.out?.rows ?? []).filter((r) => r.worth).map((r) => [r.char, r]));
  const small = rs?.out?.rows.find((r) => !r.worth) ?? null;
  // the engine's order (engine-rs buynext/play.rs); the game's own until it is ready
  const play = new Map((ps?.out?.rows ?? []).map((p) => [p.char, p]));
  const rows = list.map((r, i) => ({ r, i, p: play.get(r.c.type), rr: best.get(r.c.type) }))
    .sort((a, b) => (a.p?.rank ?? Infinity) - (b.p?.rank ?? Infinity) || a.i - b.i);
  const ranked = play.size > 0;
  // numbered: the unlocks that add to the town, most per XP first; after them the rest, nearest unlock first, unnumbered
  const isValue = (p: PlayRow | undefined) => p?.tier === 'value' && !!p.target;
  const top = ranked ? rows.filter((x) => isValue(x.p)) : rows;
  const rest = ranked ? rows.filter((x) => !isValue(x.p)) : [];
  const aimName = ps?.out?.aim === 'scripted' ? 'helper aim' : 'hand aim';
  const locked = lockedCharacters(t);
  const bp = blueprints(t);
  const on = !!helperStatus.value;
  useEffect(() => { loadCharArt(); }, [on]);

  type Row = (typeof rows)[number];
  const row = ({ r, p, rr }: Row, no: number | null) => {
    const pct = r.xpNeeded ? Math.min(100, (r.c.cur_xp / r.xpNeeded) * 100) : 100;
    const line = nextLine(p, r.house, r.houseName);
    const xp = p ? xpLine(p) : null;
    const why = p ? whyNot(p) : null;
    const runs = p ? runGoldLine(p) : null;
    return (
      <li key={r.c.type} class={`char-row${no === 1 ? ' is-top' : ''}`}>
        {no != null ? <span class="rank-no" aria-label={`Number ${no}`}>{no}</span> : null}
        <Portrait type={r.c.type} size={56} />
        <div class="char-main">
          <h3>{r.c.name} <span class="lvl">Level {r.shown}</span>
            {p?.tier === 'value' && p.target ? <span class="char-gain" title={`What its next unlock adds to your town, by the simulated harvest (${aimName}).`}>+{num1(p.target.gainH)}/h</span> : null}</h3>
          <div class="char-xp">
            <span class="xp-bar" aria-hidden="true"><span style={{ width: `${pct}%` }} /></span>
            <span class="xp-num">{r.xpNeeded ? `${num(r.c.cur_xp)} / ${num(r.xpNeeded)} XP` : 'Top level'}</span>
          </div>
          {line ? <p class="char-next">{line}</p> : r.houseName ? <p class="char-next">{r.houseName}: {houseDoes(r.house, r.c.lvl)}</p> : null}
          {xp ? <p class="char-unlock">{xp}{why ? <> · <span class="char-why">{why}</span></> : null}{runs ? <> · {runs}</> : null}</p> : null}
          {rr && paysBack(rr, hph, pace) ? (
            <div class="char-reroll" title={`${rr.tried} outcomes scored. Chance one re-roll reaches it, picking as below: ${Math.round(rr.chance * 100)} %.`}>
              <p><b>{ruleLine(rr)}</b> <b class="gain">{ruleGain(rr)}</b>{' '}
                <span class="char-reroll-cost">+{num1(rr.gainH)}/h · {costLine(rr, hph, pace)}</span></p>
              {rr.guide.length ? <p class="char-reroll-guide">{guideLine(rr.guide)}</p> : null}
            </div>
          ) : rr ? <p class="char-reroll is-muted">{notWorthLine(rr, hph, pace)}</p> : null}
          {rr?.top && (!paysBack(rr, hph, pace) || topShown(rr, rr.top)) ? <p class={`char-reroll-alt${paysBack(rr.top, hph, pace) ? '' : ' is-muted'}`}>{topLine({ ...rr.top, cost: rr.cost }, hph, pace)}</p> : null}
        </div>
      </li>
    );
  };

  return (
    <div class="characters">
      <h1 class="visually-hidden">Characters and blueprints</h1>
      <section aria-labelledby="ch-h">
        <h2 id="ch-h">{ranked ? 'Who to play next' : 'Characters'} <span class="count">{rows.length}</span></h2>
        <p class="reroll-note">{ps?.error ? `The order failed: ${ps.error}`
          : ps?.prog ? `Working out who to play next${ps.prog.total ? ` · ${Math.min(ps.prog.done + 1, ps.prog.total)} of ${ps.prog.total}` : ''}…`
          : busy && !ranked ? 'The order waits for the search to end.'
          : ranked ? 'A run gives the same XP whoever plays it, so the order is what each next unlock adds per XP.' : null}</p>
        <p class="reroll-note">{!open ? unlockLine(t)
          : rs?.error ? `Re-roll advice failed: ${rs.error}`
          : rs?.prog ? `Working out the best re-rolls${rs.prog.total ? ` · ${Math.min(rs.prog.done + 1, rs.prog.total)} of ${rs.prog.total}` : ''}…`
          : rs?.out ? (best.size ? `Guild Hall re-rolls (${rs.out.aim === 'scripted' ? 'helper aim' : 'hand aim'}) under the characters they help.` : noRerollLine(small))
          : null}</p>
        {top.length ? <ol class={`char-list${ranked ? ' is-ranked' : ''}`}>{top.map((x, k) => row(x, ranked ? k + 1 : null))}</ol> : null}
        {rest.length ? (
          <>
            <h3 class="char-sub">{top.length ? 'No gain yet' : 'No unlock adds to your harvest yet'} <span class="count">{rest.length}</span></h3>
            <p class="reroll-note">What their next unlock does is not in your harvest ({aimName}) yet, or adds under 0.1 %. Nearest unlock first.</p>
            <ul class="char-list is-later">{rest.map((x) => row(x, null))}</ul>
          </>
        ) : null}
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
