import { useEffect, useMemo, useState } from 'preact/hooks';
import { engine } from '../engine';
import type { UpgradeRow } from '../engine';
import { RES } from '../lib/appdata';
import { incomePerHour } from '../lib/economy';
import { BuyNextPanel } from '../components/BuyNext';
import { costText, num, num1, resName } from '../lib/format';
import { evaluation, goldPerRun, selected, town, go } from '../state';
import { bdef } from '../lib/appdata';
import { BuildingIcon } from '../components/Icon';

const STATE_TEXT: Record<string, string> = {
  afford: 'Affordable now', short: 'Short', busy: 'Under construction', max: 'At max level', none: 'Levels with its character',
};

const STATE_ORDER: Record<string, number> = { afford: 0, short: 1, busy: 2, none: 3, max: 4 };

export function Upgrades() {
  const t = town.value!;
  const ev = evaluation.value;
  const [rows, setRows] = useState<UpgradeRow[]>([]);
  useEffect(() => { engine.upgrades(t).then(setRows); }, [t]);

  const avgGold = t.stats.NumBattlesPlayed ? Math.round(t.total_resources_ever.kGold / t.stats.NumBattlesPlayed) : 0;
  const gpr = goldPerRun.value ?? avgGold;
  const stonePerHarvest = t.num_harvests ? t.total_resources_ever.kStone / t.num_harvests : 0;
  const income = useMemo(() => incomePerHour(t, ev).total, [t, ev]);

  const findOnMap = (id: number) => { selected.value = id; go('town'); };
  // what can be done now first (affordable, then short, under construction, levelling with its character), maxed last
  const paths = [...rows].filter((r) => r.maxLevel > 1 || r.state === 'busy').sort((a, b) => (STATE_ORDER[a.state] ?? 9) - (STATE_ORDER[b.state] ?? 9)
    || (bdef(a.type)?.cat ?? '').localeCompare(bdef(b.type)?.cat ?? '') || a.name.localeCompare(b.name));

  return (
    <div class="upgrades">
      <h1 class="visually-hidden">Buy next</h1>
      <BuyNextPanel />

      <section class="ledger" aria-labelledby="have-h">
        <h2 id="have-h">What you have and make</h2>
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
