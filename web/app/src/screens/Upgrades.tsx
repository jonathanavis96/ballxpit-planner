import { useEffect, useLayoutEffect, useMemo, useRef, useState } from 'preact/hooks';
import { engine } from '../engine';
import type { UpgradeRow } from '../engine';
import { RES } from '../lib/appdata';
import { incomePerHour, recommend } from '../lib/economy';
import { costText, duration, num, num1, resName } from '../lib/format';
import { econ, evaluation, fightWeight, goldPerRun, scoring, selected, town, go } from '../state';
import { bdef } from '../lib/appdata';
import { BuildingIcon } from '../components/Icon';

const STATE_TEXT: Record<string, string> = {
  afford: 'Affordable now', short: 'Short', busy: 'Under construction', max: 'At max level', none: 'Levels with its character',
};

/** Rows keep their identity when the order changes and glide to their new place (FLIP), so a re-rank is visible. */
function useFlip(keys: string[]) {
  const ref = useRef<HTMLOListElement>(null);
  const last = useRef(new Map<string, number>());
  useLayoutEffect(() => {
    const el = ref.current;
    if (!el) return;
    const reduce = matchMedia('(prefers-reduced-motion: reduce)').matches;
    const now = new Map<string, number>();
    el.querySelectorAll<HTMLElement>('[data-k]').forEach((li) => {
      const k = li.dataset.k!;
      const top = li.getBoundingClientRect().top;
      now.set(k, top);
      const before = last.current.get(k);
      if (!reduce && before != null && Math.abs(before - top) > 1) {
        li.animate([{ transform: `translateY(${before - top}px)` }, { transform: 'none' }], { duration: 220, easing: 'cubic-bezier(.2,.7,.2,1)' });
        li.classList.add('is-moved');
        setTimeout(() => li.classList.remove('is-moved'), 1600);
      }
    });
    last.current = now;
  }, [keys.join('|')]);
  return ref;
}

export function Upgrades() {
  const t = town.value!;
  const ev = evaluation.value;
  const [rows, setRows] = useState<UpgradeRow[]>([]);
  useEffect(() => { engine.upgrades(t).then(setRows); }, [t]);

  const avgGold = t.stats.NumBattlesPlayed ? Math.round(t.total_resources_ever.kGold / t.stats.NumBattlesPlayed) : 0;
  const gpr = goldPerRun.value ?? avgGold;
  const stonePerHarvest = t.num_harvests ? t.total_resources_ever.kStone / t.num_harvests : 0;
  const income = useMemo(() => incomePerHour(t, ev).total, [t, ev]);
  const vals = econ.value ? { ...econ.value.values, ...scoring.value.values } : null;
  const recs = useMemo(() => recommend(t, ev, rows, fightWeight.value, gpr, stonePerHarvest, vals), [t, ev, rows, fightWeight.value, gpr, JSON.stringify(vals)]);
  const flipRef = useFlip(recs.map((r) => String(r.row.id)));

  const findOnMap = (id: number) => { selected.value = id; go('town'); };
  const paths = [...rows].filter((r) => r.maxLevel > 1 || r.state === 'busy').sort((a, b) => (bdef(a.type)?.cat ?? '').localeCompare(bdef(b.type)?.cat ?? '') || a.name.localeCompare(b.name));

  return (
    <div class="upgrades">
      <section class="ledger" aria-labelledby="have-h">
        <h1 id="have-h" class="visually-hidden">Upgrades</h1>
        <dl class="facts wide">
          {RES.map((r) => (
            <div key={r}><dt>{resName(r).replace(/^./, (c) => c.toUpperCase())} in store</dt><dd>{num(t.resources[r] ?? 0)}</dd></div>
          ))}
          <div><dt>Wheat per hour</dt><dd>{num1(income.kWheat)}</dd></div>
          <div><dt>Wood per hour</dt><dd>{num1(income.kWood)}</dd></div>
          <div><dt>Stone per harvest, so far</dt><dd>{num1(stonePerHarvest)}</dd></div>
          <div>
            <dt><label for="gpr">Gold per run</label></dt>
            <dd><input id="gpr" type="number" min={0} step={10} value={gpr} class="inline-num"
              onInput={(e) => { goldPerRun.value = Number((e.currentTarget as HTMLInputElement).value) || 0; }} /></dd>
          </div>
        </dl>
        <p class="hint">Income per hour comes from staffed workstations and houses whose character has the ability on, limited by how fast the tiles in their range regrow (game data). Gold comes from runs: {num(avgGold)} per run is your average so far ({num(t.total_resources_ever.kGold)} gold over {t.stats.NumBattlesPlayed} runs); change it to plan.</p>
      </section>

      <section class="rec" aria-labelledby="rec-h">
        <div class="rec-head">
          <h2 id="rec-h">Recommended order</h2>
          <label class="slider">
            <span>Income first</span>
            <input type="range" min={0} max={1} step={0.05} value={fightWeight.value} aria-label="Balance between income and fighting power"
              onInput={(e) => { fightWeight.value = Number((e.currentTarget as HTMLInputElement).value); }} />
            <span>Fighting power first</span>
          </label>
        </div>
        <p class="hint">{vals
          ? `Ranked by benefit for each gold equivalent of cost, with the values the score uses (1 stone = ${num1(vals.kStone ?? 0)} gold, 1 wood = ${(vals.kWood ?? 0).toFixed(2)}, 1 wheat = ${(vals.kWheat ?? 0).toFixed(2)}; change them under "How the score counts" on the Town sheet).`
          : 'Ranked by benefit for each unit of scarce cost. Gold and stone count in full (stone at its top market price, 40 gold); wheat and wood count a tenth while your store covers them.'}</p>
        {recs.length ? (
          <ol class="rank" ref={flipRef}>
            {recs.map((r, i) => (
              <li key={r.row.id} data-k={String(r.row.id)} class={`rank-row state-${r.row.state}`}>
                <span class="rank-no">{i + 1}</span>
                <span class="rank-name">
                  <button type="button" class="linkish" onClick={() => findOnMap(r.row.id)}><BuildingIcon type={r.row.type} size={20} />{r.row.name}</button>
                  <span class="muted"> level {r.row.level} to {r.row.level + 1}</span>
                </span>
                <span class="rank-benefit">{r.benefitText}</span>
                <span class="rank-cost">{costText(r.row.cost)}</span>
                <span class="rank-when">
                  {r.row.state === 'afford' ? 'Affordable now' : [
                    `Short ${costText(r.row.shortBy)}`,
                    r.runsToAfford ? `about ${r.runsToAfford} ${r.row.shortBy.kGold ? (r.runsToAfford === 1 ? 'run' : 'runs') : (r.runsToAfford === 1 ? 'harvest' : 'harvests')}` : '',
                    r.hoursToAfford ? duration(r.hoursToAfford) : '',
                  ].filter(Boolean).join(', ')}
                </span>
                <span class="rank-pts muted">{bdef(r.row.type)?.upgradePts[r.row.level - 1] ?? '?'} bounces to build</span>
              </li>
            ))}
          </ol>
        ) : <p class="muted">No upgrade can be bought right now: everything is at its top level or under construction.</p>}
      </section>

      <section aria-labelledby="path-h">
        <h2 id="path-h">Every building's upgrade path</h2>
        <div class="table-wrap">
          <table class="paths">
            <thead>
              <tr><th scope="col">Building</th><th scope="col" class="n">Level</th><th scope="col">Next level costs</th><th scope="col">Next level gives</th><th scope="col" class="n">Bounces</th><th scope="col">State</th></tr>
            </thead>
            <tbody>
              {paths.map((r) => {
                const d = bdef(r.type);
                const b = t.buildings.find((x) => x.id === r.id)!;
                const nextCost = d && r.level < r.maxLevel ? d.upgradeCost[r.level - 1] : null;
                return (
                  <tr key={r.id} class={`state-${r.state}`}>
                    <th scope="row"><button type="button" class="linkish" onClick={() => findOnMap(r.id)}><BuildingIcon type={r.type} size={18} />{r.name}</button></th>
                    <td class="n">{r.level} of {r.maxLevel}</td>
                    <td>{nextCost ? costText(nextCost) : '–'}</td>
                    <td>{r.state === 'busy' ? (b.state === 'kScaffold' ? `Being built: ${b.upgrade_pts} of ${b.scaffold_bounces_needed || d?.scaffoldPts} bounces` : `Upgrading to level ${r.level + 1}: ${b.upgrade_pts} of ${d?.upgradePts[r.level - 1] ?? '?'} bounces`) : r.nextEffect || '–'}</td>
                    <td class="n">{r.level < r.maxLevel ? d?.upgradePts[r.level - 1] ?? '–' : '–'}</td>
                    <td><span class={`tag tag-${r.state}`}>{STATE_TEXT[r.state]}</span>{r.state === 'short' ? <span class="muted"> {costText(r.shortBy)}</span> : null}</td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      </section>
    </div>
  );
}
