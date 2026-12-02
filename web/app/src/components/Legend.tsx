import { BuildingIcon } from './Icon';

const ITEMS: [string, string, string][] = [
  ['kWheatField', 'var(--r-wheat)', 'Wheat'], ['kForest', 'var(--r-forest)', 'Forest'], ['kBoulder', 'var(--r-stone)', 'Boulder'],
  ['kIdleFarm', 'var(--r-work)', 'Workstation'], ['kSingleFamilyHome', 'var(--r-house)', 'House'],
  ['kVeteranHut', 'var(--r-aura)', 'House with an aura'], ['kClinic', 'var(--r-other)', 'Other building'],
];

export function Legend() {
  return (
    <ul class="legend" aria-label="Map key">
      {ITEMS.map(([t, c, label]) => (
        <li key={t}><span class="sw" style={{ background: c }}><BuildingIcon type={t} size={14} /></span>{label}</li>
      ))}
      <li><span class="sw sw-scaffold" />Scaffold</li>
      <li><span class="sw sw-planned" />Planned</li>
      <li><span class="sw sw-was" />Where a moved building stood</li>
      <li><span class="sw sw-uncovered" />Tile no one reaches</li>
    </ul>
  );
}
