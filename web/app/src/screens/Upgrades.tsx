import { useEffect, useState } from 'preact/hooks';
import { engine } from '../engine';
import type { UpgradeRow } from '../engine';
import { RES } from '../lib/appdata';
import { BuyNextPanel } from '../components/BuyNext';
import { costText, num, num1, resName } from '../lib/format';
import { goldAt, goldPos, goldRange, noIncomeWhy, runGold, upgradeLines } from '../lib/buynext';
import { econ, evaluation, goldPerRun, selected, town, go } from '../state';
import { bdef } from '../lib/appdata';
import { BuildingIcon } from '../components/Icon';

const STATE_TEXT: Record<string, string> = {
  afford: 'Yes, now', short: 'Not yet, short of', busy: 'Being built', max: 'At its highest level', none: 'Levels up with its character',
};

const STATE_ORDER: Record<string, number> = { afford: 0, short: 1, busy: 2, none: 3, max: 4 };

export function Upgrades() {
  const t = town.value!;
  const ev = evaluation.value;
  const [rows, setRows] = useState<UpgradeRow[]>([]);
  useEffect(() => { engine.upgrades(t).then(setRows); }, [t]);

  const gold = runGold(t, goldPerRun.value);
  const stonePerHarvest = t.num_harvests ? t.total_resources_ever.kStone / t.num_harvests : 0;
  const income = { kWheat: ev?.hourly?.kWheat ?? 0, kWood: ev?.hourly?.kWood ?? 0 }; // engine-rs's (appEvaluate)
  const whyNone = (r: 'kWheat' | 'kWood') => noIncomeWhy(t, r);

  // Buy next starts again only when the slider is let go
  const [drag, setDrag] = useState<number | null>(null);
  const range = goldRange(econ.value, gold.average);
  const shown = drag ?? gold.used;
  const pos = goldPos(shown, range, gold.average);
  const setGold = (v: number) => { setDrag(null); goldPerRun.value = v === gold.average ? null : v; };
  const findOnMap = (id: number) => { selected.value = id; go('town'); };
  // what can be done now first (affordable, then short, under construction); nothing at its highest level
  const lines = upgradeLines(rows).sort((a, b) => (STATE_ORDER[a.row.state] ?? 9) - (STATE_ORDER[b.row.state] ?? 9)
    || (bdef(a.row.type)?.cat ?? '').localeCompare(bdef(b.row.type)?.cat ?? '') || a.row.name.localeCompare(b.row.name));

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
          <div><dt>Wheat per hour, between harvests</dt><dd>{num1(income.kWheat)}</dd><small>{income.kWheat < 0.05 ? whyNone('kWheat') : 'made by your buildings'}</small></div>
          <div><dt>Wood per hour, between harvests</dt><dd>{num1(income.kWood)}</dd><small>{income.kWood < 0.05 ? whyNone('kWood') : 'made by your buildings'}</small></div>
          <div><dt>Stone per harvest</dt><dd>{num1(stonePerHarvest)}</dd><small>your average over {num(t.num_harvests ?? 0)} harvests</small></div>
          <div>
            <dt>Gold per run</dt><dd>{num(gold.used)}</dd>
            <small>{gold.own != null ? `your own value; your average is ${num(gold.average)}` : gold.runs ? `your average over ${num(gold.runs)} runs` : 'no runs yet'}</small>
          </div>
        </dl>
        <p class="hint">“Between harvests” is what buildings with a worker make on their own; what you collect in a harvest comes on top. Gold per run is worked out from your save ({num(gold.total)} gold over {num(gold.runs)} runs).</p>
        {gold.average > 0 && (
          <div class="gold-plan">
            <label for="gpr">Gold per run to plan with: <b>{num(shown)}</b>{shown === gold.average ? ' (your average)' : ''}</label>
            <input id="gpr" type="range" class="gold-bar" min={0} max={100} step={1} value={pos} style={{ '--fill': `${pos}%` }}
              aria-valuetext={`${num(shown)} gold`} list="gpr-avg"
              onInput={(e) => setDrag(goldAt(Number((e.currentTarget as HTMLInputElement).value), range, gold.average))}
              onChange={(e) => setGold(goldAt(Number((e.currentTarget as HTMLInputElement).value), range, gold.average))} />
            <datalist id="gpr-avg"><option value="50" /></datalist>
            <div class="gold-ends" aria-hidden="true"><span>{num(range.min)}</span><span class="gold-avg">average {num(gold.average)}</span><span>{num(range.max)}</span></div>
            <p class="hint">{range.mines ? `From no gold from your ${range.mines === 1 ? 'Gold Mine' : `${range.mines} Gold Mines`} to the most a harvest can take from ${range.mines === 1 ? 'it' : 'them'}.` : 'You have no Gold Mine with a worker.'}
              {gold.own != null && <> <button type="button" class="btn btn-s" onClick={() => setGold(gold.average)}>Use my average</button></>}</p>
          </div>
        )}
      </section>


      <section aria-labelledby="path-h">
        <h2 id="path-h">What you can upgrade</h2>
        <div class="table-wrap">
          <table class="paths">
            <thead>
              <tr><th scope="col">Building</th><th scope="col">Level</th><th scope="col">Cost of one</th><th scope="col">What it gives</th><th scope="col">Can you buy it?</th></tr>
            </thead>
            <tbody>
              {lines.map(({ key, row: r, ids }) => {
                const d = bdef(r.type);
                const b = t.buildings.find((x) => x.id === r.id);
                if (!b) return null; // another save's rows, for one render
                const nextCost = d && r.level < r.maxLevel ? d.upgradeCost[r.level - 1] : null;
                return (
                  <tr key={key} class={`state-${r.state}`}>
                    <th scope="row"><button type="button" class="linkish" onClick={() => findOnMap(r.id)}><BuildingIcon type={r.type} size={18} />{ids.length > 1 ? `${ids.length} × ` : ''}{r.name}</button></th>
                    <td>{r.level >= r.maxLevel ? `Level ${r.level}` : `${r.level} → ${r.level + 1}`}<span class="muted"> of {r.maxLevel}</span></td>
                    <td>{nextCost ? costText(nextCost) : '–'}</td>
                    <td>{r.state === 'busy' ? (b.state === 'kScaffold' ? ((b.scaffold_bounces_needed || d?.scaffoldPts) ? `Being built: workers have hit it ${b.upgrade_pts} of ${b.scaffold_bounces_needed || d?.scaffoldPts} times` : 'Being built') : `Upgrading: workers have hit it ${b.upgrade_pts} of ${d?.upgradePts[Math.min(r.level, d.upgradePts.length) - 1] ?? '?'} times`) : r.nextEffect || '–'}</td>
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
